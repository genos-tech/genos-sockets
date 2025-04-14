import random, string
from datetime import datetime, timezone
import pytz


def get_utc_now_millisec_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%s")


def get_jst_now_millisec_str():
    jst = pytz.timezone("Asia/Tokyo")
    return datetime.now(jst).strftime("%Y-%m-%d %H:%M:%S.%s")


def get_jst_now_without_millisec_str():
    jst = pytz.timezone("Asia/Tokyo")
    return datetime.now(jst).strftime("%Y-%m-%d %H:%M:%S")


def get_utc_now_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def extract_ts_without_msec(ts_str):
    return ts_str.split(".")[0]


def extract_ts_without_date_and_seconds(ts_str):
    datetime_object = datetime.strptime(
        extract_ts_without_msec(ts_str), "%Y-%m-%d %H:%M:%S"
    ).strftime("%H:%M")
    return datetime_object


def _randomname(n):
    randlst = [random.choice(string.ascii_letters + string.digits) for i in range(n)]
    return "".join(randlst)


def generate_chat_group_email(chat_group_name):
    return f"{chat_group_name}-{_randomname(10)}@weikiy.tech"


def clean_string(string):
    return string.replace("'", "''")
