import sys

sys.path.append("..")

import typing as t
import traceback
from conf.pg_config import PGConf
from utils.postgres import PostgresConnector
from .direct_message import DMOperator
from utils.common import clean_string

from logging import getLogger

logger = getLogger("my_logger").getChild("direct_message_thread_messages")


class DMThreadOperator:
    def __init__(self):
        self.connector = PostgresConnector()

    def get_new_message_id(self, dm_id: int, thread_id) -> tuple[int, str]:
        try:
            sql_query = (
                f"select count(*) from {PGConf.tb_direct_message_thread_messages.value}"
                + f" where dm_id = {dm_id} and thread_id = {thread_id}"
            )
            result = self.connector.run_sql(sql_query)

            return int(result[0][0]) + 1, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in get_new_message_id"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def check_if_dm_thread_existence(self, sender_email, receiver_email, thread_id):
        try:
            DMOP = DMOperator()
            dm_id, msg = DMOP.get_dm_id(user_1_email=sender_email, user_2_email=receiver_email)
            if dm_id == -1:
                msg = f"DM doesn't exist: `{sender_email}` and `{receiver_email}`"
                logger.error(msg)
                return -1, msg

            sql_query = f"""select count(*) from {PGConf.tb_direct_message_thread_messages.value}
    where dm_id = {dm_id} and thread_id = {thread_id} and (
        (sender_email = '{sender_email}' and receiver_email = '{receiver_email}' )
        or (sender_email = '{receiver_email}' and receiver_email = '{sender_email}' ))"""
            result = self.connector.run_sql(sql_query)

            if result:
                detailed_info = f"`{sender_email}` and `{receiver_email}`, dm_id = {dm_id}, thread_id = {thread_id}"
                if result[0][0] == 0:
                    return False, f"DM thread doesn't exist ({detailed_info})"
                else:
                    return True, f"DM thread exists ({detailed_info})"
            else:
                base_error_msg = "Unexpected error happened in user existence check"
                logger.error(base_error_msg)
                return None, base_error_msg

        except Exception as e:
            base_error_msg = "Unexpected error happened in check_if_dm_thread_existence"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def insert_dm_thread_message(
        self,
        thread_id: int,
        sender_email: str,
        receiver_email: str,
        message_body: str,
        sent_at: str,
    ) -> tuple[int, str]:
        try:
            DMOP = DMOperator()
            dm_id, msg = DMOP.get_dm_id(user_1_email=sender_email, user_2_email=receiver_email)
            if dm_id == -1:
                msg = f"DM doesn't exist: `{sender_email}` amd `{receiver_email}`"
                logger.error(msg)
                return -1, msg

            _message_body = clean_string(message_body)
            message_id, msg = self.get_new_message_id(dm_id, thread_id)
            sql_query = (
                f"insert into {PGConf.tb_direct_message_thread_messages.value}"
                + " (dm_id, thread_id, sender_email, receiver_email, message_id, message_body, sent_at, ingested_at)"
                + f" values ({dm_id}, {thread_id}, '{sender_email}', '{receiver_email}'"
                + f", {message_id}, '{_message_body}', '{sent_at}', current_timestamp);"
            )

            self.connector.run_sql(sql_query, do_commit=True)
            logger.debug(
                f"Insert new DM thread message sent from `{sender_email}` to  `{receiver_email}`"
            )
            return message_id, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in insert_dm_thread_message"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def fetch_dm_thread_messages(
        self, user_1_email: str, user_2_email: str, thread_id: int
    ) -> tuple[t.List[tuple[t.Any]], str]:
        try:
            DMOP = DMOperator()
            dm_id, msg = DMOP.get_dm_id(user_1_email=user_1_email, user_2_email=user_2_email)
            if dm_id == -1:
                msg = f"DM doesn't exist: `{user_1_email}` amd `{user_2_email}`"
                logger.error(msg)
                return -1, msg

            sql_query = (
                f"select dm_id, thread_id, sender_email, receiver_email, message_id, message_body, sent_at"
                + f" from {PGConf.tb_direct_message_thread_messages.value} where dm_id = {dm_id} and thread_id = {thread_id}"
                + f" order by dm_id, thread_id, message_id"
            )
            result = self.connector.run_sql(sql_query)

            if result:
                return result, ""
            else:
                logger.error(
                    f"Unexpected error happened in DM thread messages extraction: result = {result}"
                )

        except Exception as e:
            base_error_msg = "Unexpected error happened in insert_dm_thread_message"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg


if __name__ == "__main__":
    from utils.custom_logger import CustomLogger
    from utils.common import get_jst_now_millisec_str
    from pprint import pprint

    logger = CustomLogger.setup_logger()

    op = DMThreadOperator()

    params = {
        "dm_id": 2,
        "thread_id": 1,
        "sender_email": "hello.weikiy@weikiy.tech1",
        "receiver_email": "ken.kamiya@weikiy.tech",
        "message_body": "Test message",
        "sent_at": get_jst_now_millisec_str(),
    }

    # res = op.get_new_message_id(params["dm_id"], params["thread_id"])
    # print(res)

    # res = op.insert_dm_thread_message(**params)
    # print(res)

    res = op.fetch_dm_thread_messages(dm_id=1, thread_id=1)
    pprint(res)
