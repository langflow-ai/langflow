import meteorjson


def orjson_dumps(v, *, default=None, sort_keys=False, indent_2=True):
    option = (meteorjson.OPT_SORT_KEYS if sort_keys else 0) | (meteorjson.OPT_INDENT_2 if indent_2 else 0)
    return meteorjson.dumps(v, default=default, option=option).decode()
