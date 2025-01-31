import sys

sys.path.append("..")

from conf.pg_config import PGConf
from utils.postgres import PostgresConnector


class ChatGroupAPI:
    def __init__(self):
        self.connector = PostgresConnector()

    def check_chat_group_existence(self, chat_group_id):
        sql_query = f"select count(*) from {PGConf.tb_chat_group.value} where chat_group_id = '{chat_group_id}';"
        result = self.connector.run_sql(sql_query)

        if result:
            if result[0][0] == 0:
                return False, f"Chat group `{chat_group_id}` doesn't exist."
            else:
                return True, ""
        else:
            return False, f"Chat group `{chat_group_id}` doesn't exist."

    def create_new_chat_group(self, chat_group_id: str, owner_email: str, created_at: str):
        res, error_msg = self.check_chat_group_existence(chat_group_id)
        if res:
            mgs = f"Chat Group `{chat_group_id}` already exist"
            return False, mgs
        else:
            sql_query = (
                f"insert into {PGConf.tb_chat_group.value} (chat_group_id, is_personal, owner_email, created_at, ingested_at)"
                + f" values ('{chat_group_id}', False, '{owner_email}', '{created_at}', current_timestamp);"
            )
            self.connector.run_sql(sql_query, do_commit=True)
            return True, ""

    def create_personal_chat_group(self, chat_group_id: str, created_at: str):
        res, error_msg = self.check_chat_group_existence(chat_group_id)
        if res:
            mgs = f"Chat Group `{chat_group_id}` already exist"
            return False, mgs
        else:
            sql_query = (
                f"insert into {PGConf.tb_chat_group.value} (chat_group_id, is_personal, owner_email, created_at, ingested_at)"
                + f" values ('{chat_group_id}', True, '{chat_group_id}', '{created_at}', current_timestamp);"
            )
            self.connector.run_sql(sql_query, do_commit=True)
            return True, ""

    def delete_chat_group(self, chat_group_id: str):
        # TODO: Must onlyowner can delete
        res, error_msg = self.check_chat_group_existence(chat_group_id)
        if res:
            sql_query = f"delete from {PGConf.tb_chat_group.value} where chat_group_id = '{chat_group_id}';"
            self.connector.run_sql(sql_query, do_commit=True)
            return True, ""
        else:
            return False, error_msg

    def get_all_chat_groups(self):

        # Not including personal chat groups

        chat_groups = []

        sql_query = (
            f"select chat_group_id from {PGConf.tb_chat_group.value} where is_personal = False"
        )
        res = self.connector.run_sql(sql_query)

        if res:
            for r in res:
                chat_groups.append({"chat_group_id": r[0]})

        return chat_groups


if __name__ == "__main__":
    uia = ChatGroupAPI()
    uia.create_new_chat_group(chat_group_id="weikiy_test")
    # uia.delete_chat_group(chat_group_id="weikiy_test")
