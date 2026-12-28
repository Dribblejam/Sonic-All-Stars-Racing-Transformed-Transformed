"""A ZipFile whose deflated entries come from a content-addressed cache (owner, 2026-10-25: build times).

Rebuilding the 2.6 GB add-on recompressed every entry each time (~1.3 GB of deflate). CachedZip.writestr keeps each
entry's raw deflate stream in out/cache/zip_entries/<sha1 of the data>; an entry whose bytes were seen before is
written straight from there (CRC and sizes recomputed / stored), so only changed data is compressed. Small entries
(< MIN_SIZE) and stored ones go through zipfile as usual. The output is an ordinary zip (same deflate settings as
zipfile's default). prune() removes cache files the build did not use (call after a successful build).
"""
import collections
import hashlib
import os
import zipfile
import zlib

MIN_SIZE = 1 << 16


class CachedZip(zipfile.ZipFile):
    def __init__(self, file, mode, compression, cache_dir):
        super().__init__(file, mode, compression)
        self.cache_dir = cache_dir
        self.used = set()
        self.stats = collections.Counter()
        os.makedirs(cache_dir, exist_ok=True)

    def _raw(self, data):
        key = hashlib.sha1(data).hexdigest()
        self.used.add(key)
        path = os.path.join(self.cache_dir, key[:2], key)
        if os.path.exists(path):
            with open(path, 'rb') as f:
                raw = f.read()
            self.stats['entries from the cache'] += 1
            self.stats['MB from the cache'] += len(data) / 1e6
            return raw
        co = zlib.compressobj(zlib.Z_DEFAULT_COMPRESSION, zlib.DEFLATED, -15)
        raw = co.compress(data) + co.flush()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp%d' % os.getpid()
        with open(tmp, 'wb') as f:
            f.write(raw)
        os.replace(tmp, path)
        self.stats['entries compressed'] += 1
        self.stats['MB compressed'] += len(data) / 1e6
        return raw

    def writestr(self, zinfo_or_arcname, data, compress_type=None, compresslevel=None):
        if isinstance(data, str):
            data = data.encode('utf-8')
        if isinstance(zinfo_or_arcname, zipfile.ZipInfo):
            zinfo = zinfo_or_arcname
        else:
            zinfo = zipfile.ZipInfo(zinfo_or_arcname)._for_archive(self)
        if compress_type is not None:
            zinfo.compress_type = compress_type
        if (zinfo.compress_type != zipfile.ZIP_DEFLATED or compresslevel is not None or len(data) < MIN_SIZE
                or not self._seekable):
            return super().writestr(zinfo, data, compresslevel=compresslevel)
        raw = self._raw(data)
        with self._lock:
            if self._writing:
                raise ValueError("Can't write to the ZIP archive while an open writing handle exists.")
            zinfo.file_size = len(data)
            zinfo.compress_size = len(raw)
            zinfo.CRC = zlib.crc32(data) & 0xffffffff
            zinfo.flag_bits = 0x800  # UTF-8 names, as zipfile writes them
            if not zinfo.external_attr:
                zinfo.external_attr = 0o600 << 16
            zip64 = zinfo.file_size > zipfile.ZIP64_LIMIT or zinfo.compress_size > zipfile.ZIP64_LIMIT
            self.fp.seek(self.start_dir)
            zinfo.header_offset = self.fp.tell()
            self._writecheck(zinfo)
            self._didModify = True
            self.fp.write(zinfo.FileHeader(zip64))
            self.fp.write(raw)
            self.filelist.append(zinfo)
            self.NameToInfo[zinfo.filename] = zinfo
            self.start_dir = self.fp.tell()

    def prune(self):
        """Delete cache entries this build did not use; returns (files, MB) removed."""
        n, size = 0, 0
        for sub in os.listdir(self.cache_dir):
            d = os.path.join(self.cache_dir, sub)
            if not os.path.isdir(d):
                continue
            for f in os.listdir(d):
                if f not in self.used:
                    p = os.path.join(d, f)
                    size += os.path.getsize(p)
                    os.remove(p)
                    n += 1
        return n, size / 1e6
