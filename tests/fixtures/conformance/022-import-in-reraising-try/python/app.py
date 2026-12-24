try:
    from library import helper
except ImportError:
    raise
except OSError:
    raise


def caller():
    return helper()
