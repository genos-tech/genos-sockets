import sys

sys.path.append("..")

import typing as t
import traceback
from conf.pg_config import PGConf
from utils.postgres import PostgresConnector
from utils.common import clean_string
from .chat_group import ChatGroupOperator

from logging import getLogger

logger = getLogger("my_logger").getChild("chat_group_messages")


class ChatGroupMessagesOperator:
    def __init__(self):
        self.connector = PostgresConnector()

    def _create_new_chat_group_message_id(self, chat_group_id: int) -> tuple[int, str]:
        try:
            sql_query = (
                f"select count(*) from {PGConf.tb_chat_group_messages.value}"
                + f" where chat_group_id = {chat_group_id}"
            )
            result = self.connector.run_sql(sql_query)
            return int(result[0][0]) + 1, ""
        except Exception as e:
            base_error_msg = "Unexpected error happened in _create_new_chat_group_message_id"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def insert_chat_group_message(
        self,
        chat_group_email: str,
        message_body: str,
        sender_email: str,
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
            message_id, msg = self._create_new_chat_group_message_id(chat_group_id)
            sql_query = (
                f"insert into {PGConf.tb_chat_group_messages.value}"
                + " (chat_group_id, message_id, message_body, sender_email, sent_at, ingested_at)"
                + f" values ('{chat_group_id}', '{message_id}', '{_message_body}', '{sender_email}', '{sent_at}', current_timestamp);"
            )

            self.connector.run_sql(sql_query, do_commit=True)
            logger.debug(
                f"Insert new Chat Group message sent from `{sender_email}` to  `{chat_group_email}`"
            )
            return message_id, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in insert_chat_group_message"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def fetch_my_chat_group_messages(self, user_email: str) -> tuple[t.List[tuple[t.Any]], str]:
        try:
            sql_query = f"""
with GM_NUM_OF_REPLIES as (
    select 
        chat_group_id,
        thread_id,
        count(*) as num_of_replies
    from
        {PGConf.tb_chat_group_thread_messages.value}
    group by
        chat_group_id,
        thread_id
)
select
    B.chat_group_email,
    B.chat_group_name,
    A.message_id,
    A.message_body as content,
    A.sender_email,
    C.user_name as sender_name,
    coalesce(D.num_of_replies, 0) as num_of_replies,
    A.sent_at as ts_sent
from
    {PGConf.tb_chat_group_messages.value} as A
left join
    {PGConf.tb_chat_group.value} as B
on 
    A.chat_group_id = B.chat_group_id
left join
    {PGConf.tb_user_info.value} as C
on
    A.sender_email = C.user_email
left join
    GM_NUM_OF_REPLIES as D
on
    A.chat_group_id = D.chat_group_id and A.message_id = D.thread_id
where
    A.chat_group_id in (
        select
            chat_group_id
        from
            {PGConf.tb_chat_group_member.value}
        where
            attendee_email = '{user_email}'
    )
order by
    B.chat_group_email,
    A.message_id
"""
            result = self.connector.run_sql(sql_query)

            if result:
                return result, ""
            else:
                logger.warning(f"No messages found: result = {result}")
                return [], "No messages found"

        except Exception as e:
            base_error_msg = "Unexpected error happened in fetch_my_chat_group_messages"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def fetch_my_specific_chat_group_messages(
        self, chat_group_email: str
    ) -> tuple[t.List[tuple[t.Any]], str]:

        try:
            CGOP = ChatGroupOperator()
            chat_group_id, msg = CGOP.get_chat_group_id(chat_group_email=chat_group_email)
            if chat_group_id == -1:
                msg = f"Chat group `{chat_group_email}` doesn't exist to join"
                logger.error(msg)
                return None, msg

            sql_query = f"""
with GM_NUM_OF_REPLIES as (
    select 
        chat_group_id,
        thread_id,
        count(*) as num_of_replies
    from
        {PGConf.tb_chat_group_thread_messages.value}
    group by
        chat_group_id,
        thread_id
)
select
    B.chat_group_email,
    B.chat_group_name,
    A.message_id,
    A.message_body as content,
    A.sender_email,
    C.user_name as sender_name,
    coalesce(D.num_of_replies, 0) as num_of_replies,
    A.sent_at as ts_sent
from
    {PGConf.tb_chat_group_messages.value} as A
left join
    {PGConf.tb_chat_group.value} as B
on 
    A.chat_group_id = B.chat_group_id
left join
    {PGConf.tb_user_info.value} as C
on
    A.sender_email = C.user_email
left join
    GM_NUM_OF_REPLIES as D
on
    A.chat_group_id = D.chat_group_id and A.message_id = D.thread_id
where
    A.chat_group_id = {chat_group_id}
order by
    B.chat_group_email,
    A.message_id
"""
            result = self.connector.run_sql(sql_query)

            if result:
                return result, ""
            else:
                logger.warning(f"No messages found: result = {result}")
                return [], "No messages found"

        except Exception as e:
            base_error_msg = "Unexpected error happened in fetch_my_specific_chat_group_messages"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg


if __name__ == "__main__":
    from utils.custom_logger import CustomLogger
    from utils.common import get_jst_now_millisec_str
    from pprint import pprint

    logger = CustomLogger.setup_logger()

    op = ChatGroupMessagesOperator()
    # res = op._create_new_chat_group_message_id(chat_group_id=1)
    # pprint(res)

    params = {
        "chat_group_email": "weikiy-group@weikiy.tech1",
        "message_body": "Test message",
        "sender_email": "ken.kamiya@weikiy.tech",
        "sent_at": get_jst_now_millisec_str(),
    }
    res = op.insert_chat_group_message(**params)

    res = op.fetch_my_chat_group_messages(chat_group_email="weikiy-group@weikiy.tech1")
    pprint(res)
