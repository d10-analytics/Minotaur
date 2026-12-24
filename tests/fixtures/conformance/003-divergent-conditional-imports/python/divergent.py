def divergent(flag):
    if flag:
        from library import go
    else:
        from other import go
    go()
    value = go
    return value


def replaced_alias(flag):
    if flag:
        import library as lib
    else:
        import other as lib
    lib.go()
