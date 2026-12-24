if True:
    def choose():
        return 1
else:
    def choose():
        return 2


def caller():
    return choose()
