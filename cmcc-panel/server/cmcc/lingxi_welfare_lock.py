"""Exclude overlapping welfare state changes for one phone across processes."""

import errno
import hashlib
import os
from pathlib import Path

from .activities import ActivityError
from .file_lock import lock_exclusive, unlock
from .protocol import _phone


def default_directory():
    return Path(__file__).resolve().parents[2] / "data" / "locks" / "lingxi_welfare"


class WelfareSessionBusy(ActivityError):
    """Skip a welfare entry while another run owns this phone's whole flow."""


class WelfareAccountLock:
    def __init__(self, phone, directory=None):
        phone = _phone(phone)
        self.descriptor = None
        self._locked = False
        target = Path(directory) if directory is not None else default_directory()
        self.path = target / (hashlib.sha256(phone.encode("ascii")).hexdigest() + ".lock")
        try:
            target.mkdir(parents=True, mode=0o700, exist_ok=True)
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
            self.descriptor = os.open(self.path, flags, 0o600)
            lock_exclusive(self.descriptor)
            self._locked = True
        except OSError as error:
            self.close()
            if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                raise WelfareSessionBusy("当前账号灵犀福利官正在执行，本次已跳过") from None
            raise ActivityError("福利官跨进程互斥锁建立失败，未查询或参与活动") from None
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        descriptor, self.descriptor = self.descriptor, None
        if descriptor is not None:
            try:
                if self._locked:
                    self._locked = False
                    unlock(descriptor)
            finally:
                os.close(descriptor)
        # Keep the inode: unlinking allows two processes to hold different locks.
