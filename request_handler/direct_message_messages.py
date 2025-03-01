import sys

sys.path.append("..")

import typing as t
import traceback
from conf.pg_config import PGConf
from utils.postgres import PostgresConnector
from .direct_message import DMOperator
from utils.common import clean_string

from logging import getLogger

logger = getLogger("my_logger").getChild("direct_messages")


class DMMessageOperator:
    def __init__(self):
        self.connector = PostgresConnector()

    def _create_new_dm_message_id(self, dm_id: int) -> tuple[int, str]:
        try:
            sql_query = (
                f"select count(*) from {PGConf.tb_direct_message_messages.value}"
                + f" where dm_id = {dm_id}"
            )
            result = self.connector.run_sql(sql_query)

            return int(result[0][0]) + 1, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in _create_new_dm_message_id"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def insert_dm_message(
        self, sender_email: str, receiver_email: str, message_body: str, sent_at: str
    ) -> tuple[int, str]:
        try:
            DMOP = DMOperator()
            dm_id, msg = DMOP.get_dm_id(user_1_email=sender_email, user_2_email=receiver_email)
            if dm_id == -1:
                msg = f"DM doesn't exist: `{sender_email}` and `{receiver_email}`"
                logger.error(msg)
                return -1, ""

            _message_body = clean_string(message_body)
            message_id, msg = self._create_new_dm_message_id(dm_id)
            sql_query = (
                f"insert into {PGConf.tb_direct_message_messages.value}"
                + " (dm_id,sender_email,receiver_email,message_id,message_body,sent_at,ingested_at)"
                + f" values ({dm_id}, '{sender_email}', '{receiver_email}'"
                + f", {message_id}, '{_message_body}', '{sent_at}', current_timestamp);"
            )

            self.connector.run_sql(sql_query, do_commit=True)
            logger.debug(
                f"Insert new DM message sent from `{sender_email}` to  `{receiver_email}`"
            )
            return message_id, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in insert_dm_message"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def fetch_dm_messages(self, user_email: str) -> tuple[t.List[tuple[t.Any]], str]:
        try:
            sql_query = f"""
with DM_NUM_OF_REPLIES as (
    select 
        dm_id,
        thread_id,
        count(*) as num_of_replies
    from
        {PGConf.tb_direct_message_thread_messages.value}
    group by
        dm_id,
        thread_id
)
select
    A.sender_email,
    B.user_name as sender_name,
    A.receiver_email,
    C.user_name as receiver_name,
    A.message_id,
    A.message_body as content,
    coalesce(D.num_of_replies, 0) as num_of_replies,
    A.sent_at as sent_at
from
    {PGConf.tb_direct_message_messages.value}  as A
left join
    {PGConf.tb_user_info.value} as B
on
    A.sender_email = B.user_email
left join
    {PGConf.tb_user_info.value} as C
on
    A.receiver_email = C.user_email
left join
    DM_NUM_OF_REPLIES as D
on
    A.dm_id = D.dm_id and A.message_id = D.thread_id
where
    A.dm_id in (
        select
            dm_id
        from
            {PGConf.tb_direct_message.value}
        where
            '{user_email}' in (user_1_email, user_2_email)
    )
order by
    A.dm_id,
    A.message_id
"""
            result = self.connector.run_sql(sql_query)

            if result:
                return result, ""
            else:
                base_error_msg = "Unexpected error happened in DM messages extraction"
                logger.error(f"{base_error_msg}: result = {result}")
                return (None, base_error_msg)

        except Exception as e:
            base_error_msg = "Unexpected error happened in fetch_dm_messages"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def fetch_specific_dm_messages(
        self, user_email: str, dm_email: str
    ) -> tuple[t.List[tuple[t.Any]], str]:
        try:
            DMOP = DMOperator()
            dm_id, msg = DMOP.get_dm_id(user_1_email=user_email, user_2_email=dm_email)
            if dm_id == -1:
                msg = f"DM doesn't exist: `{user_email}` and `{dm_email}`"
                logger.error(msg)
                return None, ""

            sql_query = f"""
with DM_NUM_OF_REPLIES as (
    select 
        dm_id,
        thread_id,
        count(*) as num_of_replies
    from
        {PGConf.tb_direct_message_thread_messages.value}
    group by
        dm_id,
        thread_id
)
select
    A.sender_email,
    B.user_name as sender_name,
    A.receiver_email,
    C.user_name as receiver_name,
    A.message_id,
    A.message_body as content,
    coalesce(D.num_of_replies, 0) as num_of_replies,
    A.sent_at as sent_at
from
    {PGConf.tb_direct_message_messages.value}  as A
left join
    {PGConf.tb_user_info.value} as B
on
    A.sender_email = B.user_email
left join
    {PGConf.tb_user_info.value} as C
on
    A.receiver_email = C.user_email
left join
    DM_NUM_OF_REPLIES as D
on
    A.dm_id = D.dm_id and A.message_id = D.thread_id
where
    A.dm_id = {dm_id}
order by
    A.dm_id,
    A.message_id;
"""
            result = self.connector.run_sql(sql_query)

            if result:
                return result, ""
            else:
                base_error_msg = "Unexpected error happened in DM messages extraction"
                logger.error(f"{base_error_msg}: result = {result}")
                return (None, base_error_msg)

        except Exception as e:
            base_error_msg = "Unexpected error happened in fetch_dm_messages"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg


if __name__ == "__main__":
    from utils.custom_logger import CustomLogger
    from utils.common import get_jst_now_millisec_str
    from pprint import pprint

    logger = CustomLogger.setup_logger()

    op = DMMessageOperator()

    params = {
        "dm_id": 1,
        "sender_email": "hello.weikiy@weikiy.tech1",
        "receiver_email": "ken.kamiya@weikiy.tech",
        "message_body": "Test message",
        "sent_at": get_jst_now_millisec_str(),
    }

    # res = op._create_new_dm_message_id(params["dm_id"])
    # print(res)

    # res = op.insert_dm_message(**params)
    # print(res)

    res = op.fetch_dm_messages(dm_id=0)
    pprint(res)
