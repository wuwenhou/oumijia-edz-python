"""Shared v2 storage defaults, read once at process startup."""
import os

GIB = 1024**3

def _group_limit():
    raw = os.getenv("MAX_GROUP_GIB", "150").strip()
    if not raw.isascii() or not raw.isdecimal() or not 1 <= int(raw) <= 1024:
        raise ValueError("MAX_GROUP_GIB must be an integer from 1 to 1024")
    return int(raw)*GIB

MAX_GROUP = _group_limit()
def storage_limits(env=None):
    """Explicit opt-in settings; never lower the default automatically."""
    env = os.environ if env is None else env
    def integer(name, default, minimum, maximum):
        raw = env.get(name, str(default)).strip()
        if not raw.isascii() or not raw.isdecimal() or not minimum <= int(raw) <= maximum:
            raise ValueError(f"{name} must be an integer from {minimum} to {maximum}")
        return int(raw)*GIB
    return (integer("EDZ_V2_DISK_RESERVE_GIB",20,15,128),
            integer("EDZ_V2_PROCESS_HEADROOM_GIB",8,8,64))

RESERVE, PROCESS_HEADROOM = storage_limits()
