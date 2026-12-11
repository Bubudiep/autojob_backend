#!/usr/bin/env python
import os
import sys


def main():
    # Console Windows mặc định cp1252 → lỗi khi in tiếng Việt
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    from django.core.management import execute_from_command_line

    # `runserver` không truyền địa chỉ → dùng BACKEND_PORT trong .env (mặc định 4020)
    argv = list(sys.argv)
    if len(argv) > 1 and argv[1] == "runserver" and not any(not a.startswith("-") for a in argv[2:]):
        from django.conf import settings

        argv.append(str(settings.BACKEND_PORT))
    execute_from_command_line(argv)


if __name__ == "__main__":
    main()
