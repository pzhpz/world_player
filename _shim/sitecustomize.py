import concurrent.futures as _cf
from concurrent.futures import ThreadPoolExecutor as _TPE

class _FakePPE(_TPE):
    """Termux has no ProcessPoolExecutor; threads are enough for this app."""
    pass

_cf.ProcessPoolExecutor = _FakePPE
