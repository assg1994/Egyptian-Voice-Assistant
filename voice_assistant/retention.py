"""Retention policy for recordings/logs + log redaction. سياسة الاحتفاظ.

Pure stdlib (no numpy). Safety rules, in order:
  * inventory() never deletes anything.
  * cleanup() is dry-run by default and only ever deletes GENERATED
    recording files (mic-test-*.wav, live-test-*.wav, tmp*.wav) that sit
    directly inside recordings_dir. Anything else is untouchable, however
    old or large. Symlinks are skipped, never followed.
  * wipe_all() refuses unless confirm=True is passed explicitly.
  * Every path is resolved and checked to be inside its directory before
    any deletion (no ../ escapes, no symlink tricks).
"""
import fnmatch
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

GENERATED_PATTERNS = ("mic-test-*.wav", "live-test-*.wav", "tmp*.wav")
LOG_PATTERNS = ("*.log", "*.log.*", "*.jsonl", "*.jsonl.*")


def is_generated_recording(name):
    name = str(name).lower()
    return any(fnmatch.fnmatch(name, pat) for pat in GENERATED_PATTERNS)


def is_log_file(name):
    name = str(name).lower()
    return any(fnmatch.fnmatch(name, pat) for pat in LOG_PATTERNS)


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


class RetentionPolicy:
    """Age/size caps for generated recordings, size rotation for logs."""

    def __init__(self, recordings_dir, logs_dir, max_age_days=7,
                 max_total_mb=200, log_max_mb=5, log_keep=3):
        self.recordings_dir = Path(recordings_dir) if recordings_dir else None
        self.logs_dir = Path(logs_dir) if logs_dir else None
        self.max_age_days = float(max_age_days)
        self.max_total_mb = float(max_total_mb)
        self.log_max_mb = float(log_max_mb)
        self.log_keep = int(log_keep)

    # -- internals ---------------------------------------------------------
    def _list(self, directory):
        """Regular files directly inside directory (non-recursive)."""
        if not directory or not directory.is_dir():
            return []
        out = []
        for entry in sorted(directory.iterdir()):
            try:
                if entry.is_symlink() or not entry.is_file():
                    continue
                st = entry.stat()
            except OSError:
                continue
            out.append({"name": entry.name, "path": entry,
                        "bytes": st.st_size, "mtime": st.st_mtime})
        return out

    @staticmethod
    def _inside(path, directory):
        if directory is None:
            return False
        try:
            return Path(path).resolve().parent == Path(directory).resolve()
        except OSError:
            return False

    def _summary(self, files, predicate):
        chosen = [f for f in files if predicate(f["name"])]
        oldest = min((f["mtime"] for f in files), default=None)
        gen_oldest = min((f["mtime"] for f in chosen), default=None)
        return {
            "count": len(files),
            "bytes": sum(f["bytes"] for f in files),
            "generated_count": len(chosen),
            "generated_bytes": sum(f["bytes"] for f in chosen),
            "oldest": _iso(oldest) if oldest else None,
            "oldest_age_days": round((time.time() - oldest) / 86400, 2)
                               if oldest else None,
            "generated_oldest": _iso(gen_oldest) if gen_oldest else None,
            "generated_oldest_age_days":
                round((time.time() - gen_oldest) / 86400, 2)
                if gen_oldest else None,
            "files": [{"name": f["name"], "bytes": f["bytes"],
                       "mtime": _iso(f["mtime"]),
                       "generated": predicate(f["name"])} for f in files],
        }

    # -- public API --------------------------------------------------------
    def inventory(self):
        """Counts/bytes/oldest for recordings + logs. Deletes nothing."""
        recordings = self._summary(self._list(self.recordings_dir),
                                   is_generated_recording)
        logs = self._summary(self._list(self.logs_dir), is_log_file)
        return {
            "recordings_dir": str(self.recordings_dir) if self.recordings_dir else None,
            "logs_dir": str(self.logs_dir) if self.logs_dir else None,
            "recordings": recordings,
            "logs": logs,
            "total_bytes": recordings["bytes"] + logs["bytes"],
            "policy": {"max_age_days": self.max_age_days,
                       "max_total_mb": self.max_total_mb,
                       "log_max_mb": self.log_max_mb,
                       "log_keep": self.log_keep},
        }

    def cleanup(self, dry_run=True):
        """Delete generated recordings past the age cap, then oldest-first
        until the generated total fits max_total_mb.

        dry_run=True (default) only reports. Non-generated files are never
        candidates, even if they alone exceed the caps.
        """
        now = time.time()
        max_age_s = self.max_age_days * 86400
        cap_bytes = self.max_total_mb * 1024 * 1024
        generated = [f for f in self._list(self.recordings_dir)
                     if is_generated_recording(f["name"])]
        generated.sort(key=lambda f: f["mtime"])  # oldest first

        doomed, reasons = [], {}
        remaining = []
        for f in generated:
            if now - f["mtime"] > max_age_s:
                doomed.append(f)
                reasons[f["name"]] = "older than %g days" % self.max_age_days
            else:
                remaining.append(f)
        total = sum(f["bytes"] for f in remaining)
        while remaining and total > cap_bytes:
            f = remaining.pop(0)
            doomed.append(f)
            reasons[f["name"]] = "over %g MB cap (oldest first)" % self.max_total_mb
            total -= f["bytes"]

        deleted, errors = [], []
        if not dry_run:
            for f in doomed:
                if not self._inside(f["path"], self.recordings_dir):
                    errors.append({"name": f["name"], "error": "outside recordings_dir"})
                    continue
                try:
                    os.unlink(f["path"])
                    deleted.append(f["name"])
                except OSError as e:
                    errors.append({"name": f["name"], "error": str(e)})
        return {
            "dry_run": bool(dry_run),
            "would_delete": [f["name"] for f in doomed],
            "deleted": deleted,
            "reasons": reasons,
            "bytes_freed": sum(f["bytes"] for f in doomed
                               if f["name"] in deleted),
            "bytes_would_free": sum(f["bytes"] for f in doomed),
            "kept_generated": len(generated) - len(doomed),
            "errors": errors,
        }

    def rotate_log(self, path):
        """Size-based rotation: app.log -> app.log.1 -> ... -> app.log.N.

        Keeps `log_keep` backups; older ones are removed. Refuses paths
        outside logs_dir (when one is configured).
        """
        path = Path(path)
        if self.logs_dir is not None and not self._inside(path, self.logs_dir):
            raise ValueError("log path is outside logs_dir: %s" % path)
        if not path.is_file() or path.is_symlink():
            return {"rotated": False, "reason": "no such log file",
                    "path": str(path)}
        size = path.stat().st_size
        if size <= self.log_max_mb * 1024 * 1024:
            return {"rotated": False, "reason": "under size cap",
                    "path": str(path), "bytes": size}
        if self.log_keep <= 0:
            path.write_bytes(b"")
            return {"rotated": True, "path": str(path), "bytes": size,
                    "kept": 0, "truncated": True}
        # Drop the oldest backup, shift the rest up, move current to .1.
        oldest = Path(str(path) + ".%d" % self.log_keep)
        if oldest.exists() and not oldest.is_symlink():
            oldest.unlink()
        for n in range(self.log_keep - 1, 0, -1):
            src = Path(str(path) + ".%d" % n)
            if src.exists() and not src.is_symlink():
                os.replace(src, str(path) + ".%d" % (n + 1))
        os.replace(path, str(path) + ".1")
        path.write_bytes(b"")  # fresh empty log so writers keep working
        return {"rotated": True, "path": str(path), "bytes": size,
                "kept": self.log_keep}

    def wipe_all(self, confirm=False):
        """Delete ALL generated recordings + all log files. Needs confirm=True.

        Non-generated recordings and non-log files are still left alone.
        """
        if not confirm:
            return {"wiped": False,
                    "reason": "confirm=True is required; nothing deleted",
                    "deleted_recordings": [], "deleted_logs": [],
                    "bytes_freed": 0}
        deleted_rec, deleted_logs, errors, freed = [], [], [], 0
        for f in self._list(self.recordings_dir):
            if not is_generated_recording(f["name"]):
                continue
            if not self._inside(f["path"], self.recordings_dir):
                errors.append({"name": f["name"], "error": "outside recordings_dir"})
                continue
            try:
                os.unlink(f["path"])
                deleted_rec.append(f["name"])
                freed += f["bytes"]
            except OSError as e:
                errors.append({"name": f["name"], "error": str(e)})
        for f in self._list(self.logs_dir):
            if not is_log_file(f["name"]):
                continue
            if not self._inside(f["path"], self.logs_dir):
                errors.append({"name": f["name"], "error": "outside logs_dir"})
                continue
            try:
                os.unlink(f["path"])
                deleted_logs.append(f["name"])
                freed += f["bytes"]
            except OSError as e:
                errors.append({"name": f["name"], "error": str(e)})
        return {"wiped": True, "deleted_recordings": deleted_rec,
                "deleted_logs": deleted_logs, "bytes_freed": freed,
                "errors": errors}


# --------------------------------------------------------------------------
# Redaction for anything that might land in a log.
# --------------------------------------------------------------------------
_LABELLED_SECRET = re.compile(
    r"(?i)(باسورد|كلمة\s*السر|كلمة\s*المرور|password|passwd|pwd|"
    r"api[_-]?key|access[_-]?token|auth[_-]?token|secret|token)"
    r"((?:\s*(?:is|:|=|هو|هي|بتاعي|بتاعتي))*\s*)(\S+)")
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]+")
_KNOWN_KEYS = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{8,}|gh[pousr]_[A-Za-z0-9]{8,}|"
    r"AKIA[0-9A-Z]{12,}|AIza[0-9A-Za-z_\-]{10,}|xox[baprs]-[A-Za-z0-9\-]{8,})\b")
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# Egyptian mobile (01xxxxxxxxx, +20 1xxxxxxxxx) and generic intl numbers.
_PHONE = re.compile(
    r"(?<!\d)(?:\+20|0020|0)1[0125](?:[\s\-]?\d){8}(?!\d)"
    r"|(?<!\d)\+\d{10,15}(?!\d)"
    r"|(?<!\d)\+\d{1,3}(?:[\s\-]\d{2,4}){2,4}(?!\d)")
_CARD = re.compile(r"\b(?:\d{4}[\s\-]){3}\d{4}\b")
_LONG_DIGITS = re.compile(r"[0-9٠-٩]{8,}")


def redact(text):
    """Mask emails, phones, card/long digit runs, keys/tokens, passwords.

    Short numbers (prices, years, times) survive: "500 جنيه سنة 2026" is
    untouched. Dates like 2026-12-17 survive too (not a phone/card shape).
    """
    text = str(text)
    text = _LABELLED_SECRET.sub(lambda m: m.group(1) + m.group(2) + "[redacted]", text)
    text = _BEARER.sub("Bearer [redacted]", text)
    text = _KNOWN_KEYS.sub("[redacted]", text)
    text = _EMAIL.sub("[email]", text)
    text = _CARD.sub("[number]", text)
    text = _PHONE.sub("[phone]", text)
    text = _LONG_DIGITS.sub("[number]", text)
    return text
