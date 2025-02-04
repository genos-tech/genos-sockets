from datetime import datetime, timezone


def get_utc_now_millisec_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%s")


def get_utc_now_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def extract_ts_without_msec(ts_str):
    return ts_str.split(".")[0]


def extract_ts_without_date_and_seconds(ts_str):
    datetime_object = datetime.strptime(
        extract_ts_without_msec(ts_str), "%Y-%m-%d %H:%M:%S"
    ).strftime("%H:%M")
    return datetime_object
