def omitted_else(flag):
    if flag:
        from library import go
    go()


def importing_and_terminated(flag):
    if flag:
        from library import go
    else:
        return
    go()
