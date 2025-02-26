import sys

sys.path.append("..")

import typing as t
import traceback
from conf.pg_config import PGConf
from utils.postgres import PostgresConnector
from utils.common import clean_string
from .chat_group import ChatGroupOperator

from logging import getLogger

logger = getLogger("my_logger").getChild("chat_group_thread_messages")


class ChatGroupThreadOperator:
    def __init__(self):
        self.connector = PostgresConnector()

    def get_new_message_id(self, chat_group_id: int, thread_id) -> tuple[int, str]:
        try:
            sql_query = (
                f"select count(*) from {PGConf.tb_chat_group_thread_messages.value}"
                + f" where chat_group_id = {chat_group_id} and thread_id = {thread_id}"
            )

            result = self.connector.run_sql(sql_query)
            return int(result[0][0]) + 1, ""
        except Exception as e:
            base_error_msg = "Unexpected error happened in get_new_message_id"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def check_if_gm_thread_existence(self, chat_group_email, thread_id):
        try:
            CGOP = ChatGroupOperator()
            chat_group_id, msg = CGOP.get_chat_group_id(chat_group_email=chat_group_email)
            if chat_group_id == -1:
                msg = f"Chat Group doesn't exist: `{chat_group_email}`"
                logger.error(msg)
                return -1, msg

            sql_query = f"""select count(*) from {PGConf.tb_chat_group_thread_messages.value}
    where chat_group_id = {chat_group_id} and thread_id = {thread_id}"""
            result = self.connector.run_sql(sql_query)

            if result:
                detailed_info = f"`{chat_group_email}`: chat_group_id = {chat_group_id}, thread_id = {thread_id}"
                if result[0][0] == 0:
                    return False, f"Chat Group thread doesn't exist ({detailed_info})"
                else:
                    return True, f"Chat Group thread exists ({detailed_info})"
            else:
                base_error_msg = "Unexpected error happened in user existence check"
                logger.error(base_error_msg)
                return None, base_error_msg

        except Exception as e:
            base_error_msg = "Unexpected error happened in check_if_gm_thread_existence"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def insert_chat_group_thread_message(
        self,
        chat_group_email: str,
        thread_id: int,
        sender_email: str,
        message_body: str,
        sent_at: str,
    ) -> tuple[int, str]:
        try:
            CGOP = ChatGroupOperator()
            chat_group_id, msg = CGOP.get_chat_group_id(chat_group_email=chat_group_email)
            if chat_group_id == -1:
                msg = f"Chat group `{chat_group_email}` doesn't exist to join"
                logger.error(msg)
                return -1, msg

            _message_body = clean_string(message_body)
            message_id, msg = self.get_new_message_id(chat_group_id, thread_id)
            sql_query = (
                f"insert into {PGConf.tb_chat_group_thread_messages.value}"
                + " (chat_group_id, thread_id, message_id, message_body, sender_email, sent_at, ingested_at)"
                + f" values ({chat_group_id}, {thread_id}, {message_id}, '{_message_body}'"
                + f", '{sender_email}', '{sent_at}', current_timestamp);"
            )

            self.connector.run_sql(sql_query, do_commit=True)
            logger.debug(
                f"Insert new Chat Group thread message sent from `{sender_email}` to `{chat_group_email}`"
            )
            return message_id, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in insert_chat_group_thread_message"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def fetch_chat_group_thread_messages(
        self, chat_group_email: str, thread_id: int
    ) -> tuple[t.List[tuple[t.Any]], str]:

        try:
            CGOP = ChatGroupOperator()
            chat_group_id, msg = CGOP.get_chat_group_id(chat_group_email=chat_group_email)
            if chat_group_id == -1:
                msg = f"Chat group `{chat_group_email}` doesn't exist to join"
                logger.error(msg)
                return -1, msg

            sql_query = (
                "select chat_group_id, thread_id, message_id, message_body, sender_email, sent_at"
                + f" from {PGConf.tb_chat_group_thread_messages.value}"
                + f" where chat_group_id = {chat_group_id} and thread_id = {thread_id}"
                + " order by chat_group_id, thread_id, message_id"
            )
            result = self.connector.run_sql(sql_query)

            if result:
                return result, ""
            else:
                base_error_msg = "Unexpected error happened in fetch_chat_group_thread_messages"
                logger.error(f"{base_error_msg}: result = {result}")
                return None, base_error_msg

        except Exception as e:
            base_error_msg = "Unexpected error happened in fetch_chat_group_thread_messages"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg


if __name__ == "__main__":
    from utils.custom_logger import CustomLogger
    from utils.common import get_jst_now_millisec_str
    from pprint import pprint

    logger = CustomLogger.setup_logger()

    op = ChatGroupThreadOperator()

    params = {
        "chat_group_email": "weikiy-group@weikiy.tech1",
        "thread_id": 1,
        "sender_email": "ken.kamiya@weikiy.tech",
        "message_body": "Test message",
        "sent_at": get_jst_now_millisec_str(),
    }

    res = op.get_new_message_id(chat_group_id=5, thread_id=1)
    print(res)

    res = op.insert_chat_group_thread_message(**params)
    print(res)

    res = op.fetch_chat_group_thread_messages(
        chat_group_email=params["chat_group_email"], thread_id=params["thread_id"]
    )
    pprint(res)
