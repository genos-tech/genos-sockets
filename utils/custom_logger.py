import datetime


def logger(message):
    now = str(datetime.datetime.now())
    print(f"[{now}] {message}")
