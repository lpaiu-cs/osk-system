"""전사를 여는 순간마다 저장소의 변경 잠금(`core.mutation_lock`)이 잡혀 있었는지 적는다."""
import contextlib
from unittest import mock


def _held(vault) -> bool:
    from osk import core
    from osk._portalock import lock_exclusive, unlock
    with open(core.mutation_lock_path(vault), "a") as stream:
        try:
            lock_exclusive(stream, blocking=False)
        except OSError:
            return True
        unlock(stream)
        return False


@contextlib.contextmanager
def transcript_opens(vault):
    from osk import native_io
    opens, real = [], native_io.open_native

    def opened(path):
        opens.append(_held(vault))
        return real(path)
    with mock.patch.object(native_io, "open_native", opened):
        yield opens
