import sys
import logging

sys.path.append("..")

from conf.pg_config import PGConf
from utils.postgres import PostgresConnector

logger = logging.getLogger(__name__)


class ChatGroupMessagesOperator:
    def __init__(self):
        self.connector = PostgresConnector()

    def _char_check(self, string):
        return string.replace("'", "''")

    def _get_num_of_messages(self, chat_group_email, sender_email, is_dm):
        if is_dm:
            sql_query = (
                f"select count(*) from {PGConf.tb_chat_group_messages.value}"
                + f" where (chat_group_email = '{chat_group_email}' and sender_email = '{sender_email}')"
                + f" or (chat_group_email = '{sender_email}' and sender_email = '{chat_group_email}');"
            )
        else:
            sql_query = (
                f"select count(*) from {PGConf.tb_chat_group_messages.value}"
                + f" where chat_group_email = '{chat_group_email}';"
            )

        result = self.connector.run_sql(sql_query)

        try:
            return int(result[0][0])
        except Exception as e:
            logger.error(f"Failed to fetch the number of messages: {e}")
            raise

    def insert_message(
        self,
        chat_group_email: str,
        sender_email: str,
        sender_name: str,
        message_body: str,
        sent_at: str,
        is_dm: bool,
    ):
        _message_body = self._char_check(message_body)
        message_id = self._get_num_of_messages(chat_group_email, sender_email, is_dm) + 1
        sql_query = (
            f"insert into {PGConf.tb_chat_group_messages.value} (chat_group_email, sender_email, sender_name, message_id, message_body, sent_at, ingested_at)"
            + f" values ('{chat_group_email}', '{sender_email}', '{sender_name}', '{message_id}', '{_message_body}', '{sent_at}', current_timestamp);"
        )
        self.connector.run_sql(sql_query, do_commit=True)

        return message_id

    def fetch_messages_by_offset(self, user_email: str, start_offset: int):
        sql_query = f"""select 
    A.chat_group_email,
    B.chat_group_name,
    B.is_dm,
    A.message_id,
    A.message_body as content,
    A.sender_email as user_email,
    A.sender_name as user_name,
    A.sent_at as ts_sent
from CHAT_GROUP_MESSAGES as A
left join CHAT_GROUP as B
    on A.chat_group_email = B.chat_group_email
where A.chat_group_email in (
    select chat_group_email from CHAT_GROUP_MEMBER where user_email = '{user_email}'
    )
order by 
    chat_group_email, message_id
"""
        res = self.connector.run_sql(sql_query)
        return res


if __name__ == "__main__":
    from pprint import pprint

    uia = ChatGroupMessagesOperator()
    params = {"user_name": "kentaro.kamiya.0425@gmail.com", "start_offset": 3}
    res = uia.fetch_messages_by_offset(**params)
    pprint(res)
