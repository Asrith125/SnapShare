/**
 * SnapShare AI Automatic Folder Sync (Browser File System Access API + IndexedDB Resume)
 * Implements Slide 4:
 *   01 Choose a folder (recursive subfolders, JPG/JPEG)
 *   02 Watch for changes (existing & new files, wait for file writes to settle)
 *   03 Verify uploads (consult server sync-manifest before skipping; verify published response)
 *   04 Resume (persist DirectoryHandle in IndexedDB across refreshes)
 */
(function (global) {
  "use strict";

  const DB_NAME = "snapshare_sync_db";
  const STORE_NAME = "folder_handles";
  const POLL_INTERVAL_MS = 2500;
  const SETTLE_MS = 1600;

  function openHandleDb() {
    return new Promise((resolve, reject) => {
      if (!("indexedDB" in global)) {
        reject(new Error("IndexedDB unavailable"));
        return;
      }
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) {
          db.createObjectStore(STORE_NAME, { keyPath: "eventId" });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  async function saveHandleRecord(eventId, handle, folderName) {
    try {
      const db = await openHandleDb();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE_NAME, "readwrite");
        tx.objectStore(STORE_NAME).put({
          eventId: Number(eventId),
          handle: handle,
          folderName: folderName,
          savedAt: new Date().toISOString(),
        });
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
      db.close();
    } catch (_) {
      // Ignore IndexedDB quota/private-mode errors gracefully
    }
  }

  async function loadHandleRecord(eventId) {
    try {
      const db = await openHandleDb();
      const rec = await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE_NAME, "readonly");
        const req = tx.objectStore(STORE_NAME).get(Number(eventId));
        req.onsuccess = () => resolve(req.result || null);
        req.onerror = () => reject(req.error);
      });
      db.close();
      return rec;
    } catch (_) {
      return null;
    }
  }

  async function clearHandleRecord(eventId) {
    try {
      const db = await openHandleDb();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE_NAME, "readwrite");
        tx.objectStore(STORE_NAME).delete(Number(eventId));
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
      db.close();
    } catch (_) {
      // Ignore
    }
  }

  function isCandidateJpeg(filename) {
    const lower = (filename || "").toLowerCase();
    if (!filename || filename.startsWith(".") || filename.startsWith("~")) {
      return false;
    }
    if (lower.endsWith(".tmp") || lower.endsWith(".part") || lower.endsWith(".crdownload")) {
      return false;
    }
    return lower.endsWith(".jpg") || lower.endsWith(".jpeg");
  }

  async function sha256Hex(file) {
    if (!(global.crypto && global.crypto.subtle)) {
      return null;
    }
    const buf = await file.arrayBuffer();
    const digest = await global.crypto.subtle.digest("SHA-256", buf);
    return Array.from(new Uint8Array(digest))
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
  }

  async function walkDirectory(dirHandle, prefix, outList) {
    for await (const [name, entry] of dirHandle.entries()) {
      const rel = prefix ? prefix + "/" + name : name;
      if (entry.kind === "directory") {
        if (!name.startsWith(".")) {
          await walkDirectory(entry, rel, outList);
        }
      } else if (entry.kind === "file" && isCandidateJpeg(name)) {
        outList.push({ handle: entry, name: name, relativePath: rel });
      }
    }
  }

  class FolderSyncEngine {
    constructor(callbacks) {
      this.cb = callbacks || {};
      this.eventId = null;
      this.dirHandle = null;
      this.folderName = "";
      this.running = false;
      this.scanning = false;
      this.fastHdMode = false;
      this.timer = null;
      this.fileStates = new Map();
      this.feed = [];
      this.stats = {
        discovered: 0,
        settling: 0,
        uploaded: 0,
        skipped: 0,
        errors: 0,
      };
    }

    supportsDirectoryPicker() {
      return typeof global.showDirectoryPicker === "function";
    }

    setFastHdMode(enabled) {
      this.fastHdMode = Boolean(enabled);
    }

    _loadFastCache() {
      if (!this.eventId) return {};
      try {
        return JSON.parse(global.localStorage.getItem("snapshare_fast_cache_" + this.eventId) || "{}") || {};
      } catch (_) {
        return {};
      }
    }

    _saveFastCache(map) {
      if (!this.eventId) return;
      try {
        global.localStorage.setItem("snapshare_fast_cache_" + this.eventId, JSON.stringify(map));
      } catch (_) {
        // Ignore storage quota errors
      }
    }

    async _maybeOptimizeJpeg(file) {
      if (!this.fastHdMode || file.size <= 2 * 1024 * 1024 || typeof global.createImageBitmap !== "function") {
        return { uploadBlob: file, resized: false };
      }
      try {
        const bmp = await global.createImageBitmap(file);
        const longest = Math.max(bmp.width, bmp.height);
        if (longest <= 3000) {
          bmp.close();
          return { uploadBlob: file, resized: false };
        }
        const scale = 3000 / longest;
        const w = Math.max(1, Math.round(bmp.width * scale));
        const h = Math.max(1, Math.round(bmp.height * scale));
        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext("2d");
        ctx.drawImage(bmp, 0, 0, w, h);
        bmp.close();
        const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.9));
        if (blob && blob.size > 0 && blob.size < file.size) {
          return { uploadBlob: blob, resized: true };
        }
      } catch (_) {
        // Fall back to original bytes gracefully
      }
      return { uploadBlob: file, resized: false };
    }

    _emitState(extra) {
      if (typeof this.cb.onStateChange === "function") {
        this.cb.onStateChange({
          eventId: this.eventId,
          folderName: this.folderName,
          hasHandle: Boolean(this.dirHandle),
          running: this.running,
          scanning: this.scanning,
          stats: Object.assign({}, this.stats),
          feed: this.feed.slice(0, 40),
          ...(extra || {}),
        });
      }
    }

    _logFeed(relativePath, statusLabel, detail) {
      const item = {
        relativePath,
        statusLabel,
        detail: detail || "",
        at: new Date().toLocaleTimeString(),
      };
      this.feed.unshift(item);
      if (this.feed.length > 60) {
        this.feed.length = 60;
      }
    }

    async setEvent(eventId) {
      this.stop(false);
      this.eventId = Number(eventId);
      this.dirHandle = null;
      this.folderName = "";
      this.fileStates.clear();
      this.feed = [];
      this.stats = { discovered: 0, settling: 0, uploaded: 0, skipped: 0, errors: 0 };

      const saved = await loadHandleRecord(this.eventId);
      if (!saved || !saved.handle) {
        this._emitState({ resumeStatus: "none" });
        return;
      }

      this.folderName = saved.folderName || saved.handle.name || "Saved folder";
      let perm = "prompt";
      try {
        perm = await saved.handle.queryPermission({ mode: "read" });
      } catch (_) {
        perm = "prompt";
      }

      if (perm === "granted") {
        this.dirHandle = saved.handle;
        this._logFeed(this.folderName, "Restored", "Folder access restored automatically");
        this._emitState({ resumeStatus: "restored" });
        const wasRunning = global.localStorage.getItem("snapshare_sync_active_" + this.eventId) === "1";
        if (wasRunning) {
          this.start();
        }
      } else {
        this.pendingHandle = saved.handle;
        this._emitState({ resumeStatus: "needs_permission" });
      }
    }

    async chooseFolder() {
      if (!this.eventId) return;
      if (!this.supportsDirectoryPicker()) {
        throw new Error("File System Access API is not supported in this browser. Use Chrome or Edge, or use the compatibility folder import.");
      }
      const handle = await global.showDirectoryPicker({ mode: "read" });
      this.dirHandle = handle;
      this.pendingHandle = null;
      this.folderName = handle.name || "Selected folder";
      this.fileStates.clear();
      await saveHandleRecord(this.eventId, handle, this.folderName);
      this._logFeed(this.folderName, "Folder selected", "Watching all JPG files & subfolders");
      this._emitState({ resumeStatus: "ready" });
      await this.start();
    }

    async resumeSavedFolder() {
      if (!this.pendingHandle) return false;
      const perm = await this.pendingHandle.requestPermission({ mode: "read" });
      if (perm !== "granted") {
        this._emitState({ resumeStatus: "needs_permission" });
        return false;
      }
      this.dirHandle = this.pendingHandle;
      this.pendingHandle = null;
      this._logFeed(this.folderName, "Resumed", "Folder permission restored");
      this._emitState({ resumeStatus: "restored" });
      await this.start();
      return true;
    }

    async forgetFolder() {
      this.stop(true);
      this.dirHandle = null;
      this.pendingHandle = null;
      this.folderName = "";
      this.fileStates.clear();
      if (this.eventId) {
        await clearHandleRecord(this.eventId);
      }
      this._emitState({ resumeStatus: "none" });
    }

    async start() {
      if (!this.eventId || !this.dirHandle) return;
      if (this.running) return;
      this.running = true;
      global.localStorage.setItem("snapshare_sync_active_" + this.eventId, "1");
      this._emitState();
      await this.scanOnce();
      this.timer = setInterval(() => {
        this.scanOnce();
      }, POLL_INTERVAL_MS);
    }

    stop(clearPersistFlag) {
      this.running = false;
      if (this.timer) {
        clearInterval(this.timer);
        this.timer = null;
      }
      if (clearPersistFlag && this.eventId) {
        global.localStorage.removeItem("snapshare_sync_active_" + this.eventId);
      }
      this._emitState();
    }

    async _fetchServerManifest() {
      const res = await fetch("/api/events/" + this.eventId + "/sync-manifest", {
        cache: "no-store",
      });
      if (!res.ok) {
        const err = new Error("Could not fetch server sync manifest (" + res.status + ")");
        err.status = res.status;
        throw err;
      }
      return res.json();
    }

    async scanOnce(retryErrors) {
      if (this.scanning || !this.dirHandle || !this.eventId) return;
      this.scanning = true;
      this._emitState();

      try {
        const entries = [];
        await walkDirectory(this.dirHandle, "", entries);
        this.stats.discovered = entries.length;

        const now = Date.now();
        const readyQueue = [];
        let settlingCount = 0;

        for (const item of entries) {
          let file;
          try {
            file = await item.handle.getFile();
          } catch (_) {
            continue;
          }
          const prev = this.fileStates.get(item.relativePath);
          const sameSig =
            prev &&
            prev.size === file.size &&
            prev.lastModified === file.lastModified;

          if (!sameSig || file.size === 0) {
            this.fileStates.set(item.relativePath, {
              size: file.size,
              lastModified: file.lastModified,
              firstStableAt: now,
              stableTicks: 0,
              status: "settling",
            });
            settlingCount += 1;
            continue;
          }

          if (prev.status === "verified" || prev.status === "skipped" || (prev.status === "error" && !retryErrors)) {
            continue;
          }

          prev.stableTicks += 1;
          const settledMs = now - prev.firstStableAt;
          if (prev.stableTicks >= 1 && settledMs >= SETTLE_MS) {
            prev.status = "ready";
            readyQueue.push({ item, file, state: prev });
          } else {
            settlingCount += 1;
          }
        }

        this.stats.settling = settlingCount;
        this._emitState();

        if (readyQueue.length > 0) {
          await this._uploadBatch(
            readyQueue.map((entry) => ({
              relativePath: entry.item.relativePath,
              name: entry.item.name,
              file: entry.file,
              state: entry.state,
            })),
            true
          );
        }
      } catch (err) {
        if (err && err.status === 404) {
          this.stop(true);
          this._logFeed(
            this.folderName || "Sync",
            "Event missing (404)",
            "Event not found on server — refresh Studio events list"
          );
          if (typeof this.cb.onEventMissing === "function") {
            this.cb.onEventMissing(this.eventId);
          }
        } else if (err && err.status === 401) {
          this.stop(false);
          this._logFeed(this.folderName || "Sync", "Session expired", "Please sign in again");
        } else {
          this._logFeed(this.folderName || "Sync", "Scan warning", err.message || "Could not scan folder");
        }
      } finally {
        this.scanning = false;
        this._emitState();
      }
    }

    async _uploadBatch(items, stopWhenPaused) {
      const manifest = await this._fetchServerManifest();
      const publishedHashes = new Set();
      const publishedRelSize = new Map();
      const publishedRelPaths = new Set();
      for (const p of manifest.published || []) {
        if (p.file_hash) publishedHashes.add(p.file_hash);
        if (p.relative_path) {
          publishedRelSize.set(p.relative_path, Number(p.file_size || 0));
          publishedRelPaths.add(p.relative_path);
        }
      }

      const fastCache = this._loadFastCache();
      let fastCacheDirty = false;
      let uploadedInPass = 0;
      let queueCursor = 0;
      const concurrency = Math.min(2, items.length);

      const uploadWorker = async () => {
        while (queueCursor < items.length) {
          if (stopWhenPaused && !this.running && items.length > 1) break;
          const entry = items[queueCursor++];
          const { file, relativePath, name, state } = entry;

          try {
            const fileSig = `${file.size}:${file.lastModified}`;
            const fastMatched =
              this.fastHdMode &&
              fastCache[relativePath] === fileSig &&
              publishedRelPaths.has(relativePath);

            const hash = fastMatched ? null : await sha256Hex(file);
            const alreadyOnServer = fastMatched || (
              hash
                ? publishedHashes.has(hash)
                : publishedRelSize.get(relativePath) === file.size
            );

            if (alreadyOnServer) {
              if (state) state.status = "skipped";
              this.stats.skipped += 1;
              this._logFeed(relativePath, "Verified existing", "Already published in gallery");
              this._emitState();
              continue;
            }

            const opt = await this._maybeOptimizeJpeg(file);
            const fd = new FormData();
            fd.append("file", opt.uploadBlob, name);
            fd.append("relative_path", relativePath);
            fd.append("source", "folder_sync");
            if (this.folderName) {
              fd.append("folder_hint", this.folderName);
            }

            const upRes = await fetch("/api/events/" + this.eventId + "/photos", {
              method: "POST",
              body: fd,
            });
            const upData = await upRes.json();
            if (!upRes.ok || !upData.verified) {
              throw new Error(upData.error || "Server verification failed");
            }

            if (state) state.status = "verified";
            if (opt.resized) {
              fastCache[relativePath] = fileSig;
              fastCacheDirty = true;
            }
            if (upData.duplicate) {
              this.stats.skipped += 1;
              this._logFeed(relativePath, "Verified duplicate", "Already published on server");
            } else {
              this.stats.uploaded += 1;
              uploadedInPass += 1;
              this._logFeed(
                relativePath,
                opt.resized ? "Published HD & verified" : "Published & verified",
                "Live in guest gallery"
              );
            }
            if (hash) publishedHashes.add(hash);
            publishedRelPaths.add(relativePath);
          } catch (err) {
            if (state) state.status = "error";
            this.stats.errors += 1;
            this._logFeed(relativePath, "Error", err.message || "Upload failed");
          }
          this._emitState();
        }
      };

      await Promise.all(Array.from({ length: concurrency }, () => uploadWorker()));
      if (fastCacheDirty) this._saveFastCache(fastCache);

      if (uploadedInPass > 0 && typeof this.cb.onPhotosPublished === "function") {
        this.cb.onPhotosPublished(uploadedInPass);
      }
    }

    async uploadFallbackFiles(fileList) {
      if (!this.eventId || !fileList || !fileList.length) return;
      const candidates = Array.from(fileList).filter((f) => isCandidateJpeg(f.name));
      if (!candidates.length) {
        throw new Error("No JPG/JPEG files found in the selected folder.");
      }
      await this._uploadBatch(
        candidates.map((file) => ({
          relativePath: file.webkitRelativePath || file.name,
          name: file.name,
          file,
          state: null,
        })),
        false
      );
    }
  }

  global.SnapFolderSyncEngine = FolderSyncEngine;
})(window);
