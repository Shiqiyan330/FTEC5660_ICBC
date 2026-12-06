"""Local restricted-PDF replay checks for a trusted, isolated Linux worker."""

from contextlib import contextmanager
import os
from pathlib import Path
import re
import socket
import stat

from .policy import PolicyError


def _require_offline_worker():
    try:
        live_interfaces = {name for _, name in socket.if_nameindex()}
        status = dict(line.split(":\t", 1) for line in Path("/proc/self/status").read_text().splitlines()
                      if ":\t" in line)
        offline = (os.name == "posix" and live_interfaces == {"lo"}
                   and os.geteuid() != 0 and status.get("NoNewPrivs") == "1"
                   and all(int(status.get(field, "1"), 16) == 0
                           for field in ("CapEff", "CapPrm", "CapBnd", "CapAmb"))
                   and os.statvfs("/").f_flag & os.ST_RDONLY
                   and not Path("/var/run/docker.sock").exists())
    except (AttributeError, OSError, ValueError):
        offline = False
    if not offline:
        raise PolicyError("restricted_pdf_requires_offline_worker")


def _canonical_directory(path):
    directory = Path(path).absolute()
    try:
        if directory != directory.resolve(strict=True) or not directory.is_dir():
            raise PolicyError("restricted_pdf_invalid_directory")
    except (OSError, RuntimeError):
        raise PolicyError("restricted_pdf_invalid_directory") from None
    return directory


def _readonly(directory):
    return bool(os.statvfs(directory).f_flag & os.ST_RDONLY)


class RestrictedPdfAccess:
    """Bind offline replay to operator-supplied input digests and private output storage."""

    def __init__(self, *, manifest_path, source_root, output_root, code_root, source_digests):
        _require_offline_worker()
        self.source_root = _canonical_directory(source_root)
        self.output_root = _canonical_directory(output_root)
        self.code_root = _canonical_directory(code_root)
        self.manifest_path = self._input_path(manifest_path)
        if not _readonly(self.source_root) or not _readonly(self.code_root):
            raise PolicyError("restricted_pdf_requires_readonly_inputs")
        if (self.output_root.is_relative_to(self.source_root) or self.source_root.is_relative_to(self.output_root)
                or self.output_root.is_relative_to(self.code_root) or self.code_root.is_relative_to(self.output_root)):
            raise PolicyError("restricted_pdf_output_scope_invalid")
        self.source_digests = dict(source_digests)
        if len(self.source_digests) != len(source_digests) or not all(
            re.fullmatch(r"[a-f0-9]{64}", digest) for digest in self.source_digests.values()
        ):
            raise PolicyError("restricted_pdf_invalid_source_approval")
        self._output_identity = None
        with self._output_directory() as directory:
            attributes = os.fstat(directory)
            self._output_identity = attributes.st_dev, attributes.st_ino

    def _input_path(self, path):
        candidate = Path(path).absolute()
        try:
            if (not candidate.is_relative_to(self.source_root) or candidate != candidate.resolve(strict=True)
                    or not candidate.is_file() or not _readonly(candidate)):
                raise PolicyError("restricted_pdf_input_scope_invalid")
        except (OSError, RuntimeError):
            raise PolicyError("restricted_pdf_input_scope_invalid") from None
        return candidate

    def validate_inputs(self, source_root, report, sources):
        _require_offline_worker()
        if (_canonical_directory(source_root) != self.source_root
                or len(sources) != len(set(sources)) or set(sources) != self.source_digests.keys()):
            raise PolicyError("restricted_pdf_input_scope_invalid")
        for name in [report, *sources]:
            self._input_path(self.source_root / name)

    def validate_outputs(self, paths):
        names = []
        for path in paths:
            target = Path(path).absolute()
            if target.parent != self.output_root or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.json", target.name):
                raise PolicyError("restricted_pdf_output_scope_invalid")
            names.append(target.name)
        if len(set(names)) != len(names):
            raise PolicyError("restricted_pdf_output_scope_invalid")
        with self._output_directory() as directory:
            for name in names:
                try:
                    os.stat(name, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise PolicyError("restricted_pdf_output_exists")
        return names

    @contextmanager
    def _output_directory(self):
        try:
            directory = os.open(self.output_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            raise PolicyError("restricted_pdf_output_scope_invalid") from None
        try:
            attributes = os.fstat(directory)
            if (attributes.st_uid != os.geteuid() or stat.S_IMODE(attributes.st_mode) != 0o700
                    or os.fstatvfs(directory).f_flag & os.ST_RDONLY
                    or self._output_identity not in (None, (attributes.st_dev, attributes.st_ino))):
                raise PolicyError("restricted_pdf_output_scope_invalid")
            yield directory
        finally:
            os.close(directory)

    def write_outputs(self, paths_and_bytes):
        _require_offline_worker()
        names = self.validate_outputs([path for path, _ in paths_and_bytes])
        with self._output_directory() as directory:
            created = []
            try:
                for name, (_, payload) in zip(names, paths_and_bytes, strict=True):
                    handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                     0o600, dir_fd=directory)
                    created.append(name)
                    with os.fdopen(handle, "wb") as stream:
                        stream.write(payload)
            except OSError:
                for name in created:
                    try:
                        os.unlink(name, dir_fd=directory)
                    except OSError:
                        pass
                raise PolicyError("restricted_pdf_private_write_failed") from None
