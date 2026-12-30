"""One native Migu game login per phone, shared by every CLI and scheduler."""

import errno
import hashlib
import os
from pathlib import Path

from .activities import ActivityError
from .file_lock import lock_exclusive, unlock
from .protocol import _phone


def default_directory():
    return Path(__file__).resolve().parents[2] / "data" / "locks" / "guandan"


class GameSessionBusy(ActivityError):
    """Skip this game step while another task owns the phone's native login."""


class NativeGameLock:
    def __init__(self, phone, directory=None, *, timeout=0, progress=None):
        phone = _phone(phone)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 <= timeout <= 3600:
            raise ActivityError("掼蛋同号会话参数格式不正确")
        self.descriptor = None
        self._locked = False
        target = Path(directory) if directory is not None else default_directory()
        digest = hashlib.sha256(phone.encode("ascii")).hexdigest()
        self.path = target / (digest + ".lock")
        try:
            target.mkdir(parents=True, mode=0o700, exist_ok=True)
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
            self.descriptor = os.open(self.path, flags, 0o600)
            # Keep legacy arguments compatible, but never wait for another task.
            lock_exclusive(self.descriptor)
            self._locked = True
        except OSError as error:
            self.close()
            if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                raise GameSessionBusy("当前账号掼蛋游戏正在执行，本次已跳过") from None
            raise ActivityError("掼蛋跨进程互斥锁建立失败，未启动游戏登录") from None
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
        # Never unlink the inode: concurrent tasks must share the same lock.
