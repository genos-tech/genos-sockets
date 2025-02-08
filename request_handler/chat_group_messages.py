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

    def _get_num_of_messages(self, chat_group_id):
        sql_query = f"select count(*) from {PGConf.tb_chat_group_messages.value} where chat_group_id = '{chat_group_id}';"
        result = self.connector.run_sql(sql_query)

        try:
            return int(result[0][0])
        except Exception as e:
            logger.error(f"Failed to fetch the number of messages: {e}")
            raise

    def insert_message(
        self, chat_group_id: str, sender_id: str, sender_name: str, message_body: str, sent_at: str
    ):
        _message_body = self._char_check(message_body)
        message_id = self._get_num_of_messages(chat_group_id) + 1
        sql_query = (
            f"insert into {PGConf.tb_chat_group_messages.value} (chat_group_id, sender_id, sender_name, message_id, message_body, sent_at, ingested_at)"
            + f" values ('{chat_group_id}', '{sender_id}', '{sender_name}', '{message_id}', '{_message_body}', '{sent_at}', current_timestamp);"
        )
        self.connector.run_sql(sql_query, do_commit=True)
        
        return message_id

    def fetch_messages_by_offset(self, chat_group_id: str, start_offset: int):
        sql_query = (
            f"select message_id, sender_name, message_body, sent_at from {PGConf.tb_chat_group_messages.value}"
            + f" where chat_group_id = '{chat_group_id}' and message_id >= {start_offset} order by message_id"
        )
        res = self.connector.run_sql(sql_query)
        return res


if __name__ == "__main__":
    uia = ChatGroupMessagesOperator()
    params = {"chat_group_id": "g5", "start_offset": 3}
    uia.fetch_messages_by_offset(**params)
