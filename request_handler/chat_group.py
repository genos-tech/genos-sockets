import sys

sys.path.append("..")

from conf.pg_config import PGConf
from utils.postgres import PostgresConnector


class ChatGroupOperator:
    def __init__(self):
        self.connector = PostgresConnector()

    def check_chat_group_existence(self, chat_group_email):
        sql_query = f"select count(*) from {PGConf.tb_chat_group.value} where chat_group_email = '{chat_group_email}';"
        result = self.connector.run_sql(sql_query)

        if result:
            if result[0][0] == 0:
                return False, f"Chat group `{chat_group_email}` doesn't exist."
            else:
                return True, ""
        else:
            return False, f"Chat group `{chat_group_email}` doesn't exist."

    def create_new_chat_group(
        self, chat_group_email: str, chat_group_name: str, owner_email: str, created_at: str
    ):
        res, error_msg = self.check_chat_group_existence(chat_group_email)
        if res:
            mgs = f"Chat Group `{chat_group_name}` already exist"
            return False, mgs
        else:
            sql_query = (
                f"insert into {PGConf.tb_chat_group.value} (chat_group_email, chat_group_name, is_dm, owner_email, created_at, ingested_at)"
                + f" values ('{chat_group_email}', '{chat_group_name}', False, '{owner_email}', '{created_at}', current_timestamp);"
            )
            self.connector.run_sql(sql_query, do_commit=True)
            return True, ""

    def create_personal_chat_group(
        self, chat_group_email: str, chat_group_name: str, created_at: str
    ):
        res, error_msg = self.check_chat_group_existence(chat_group_email)
        if res:
            mgs = f"Chat Group `{chat_group_email}` already exist"
            return False, mgs
        else:
            sql_query = (
                f"insert into {PGConf.tb_chat_group.value} (chat_group_email, chat_group_name, is_dm, owner_email, created_at, ingested_at)"
                + f" values ('{chat_group_email}', '{chat_group_name}', True, '{chat_group_email}', '{created_at}', current_timestamp);"
            )
            self.connector.run_sql(sql_query, do_commit=True)
            return True, ""

    def delete_chat_group(self, chat_group_email: str):
        # TODO: Must onlyowner can delete
        res, error_msg = self.check_chat_group_existence(chat_group_email)
        if res:
            sql_query = f"delete from {PGConf.tb_chat_group.value} where chat_group_email = '{chat_group_email}';"
            self.connector.run_sql(sql_query, do_commit=True)
            return True, ""
        else:
            return False, error_msg

    def get_all_chat_groups(self):

        # Not including personal chat groups

        chat_groups = []

        sql_query = f"select chat_group_email, chat_group_name from {PGConf.tb_chat_group.value} where is_dm = False"
        res = self.connector.run_sql(sql_query)

        if res:
            for r in res:
                chat_groups.append({"chat_group_email": r[0], "chat_group_name": r[1]})

        return chat_groups

    def check_is_dm_chat_group(self, chat_group_email):
        sql_query = f"select is_dm from {PGConf.tb_chat_group.value} where chat_group_email = '{chat_group_email}';"
        result = self.connector.run_sql(sql_query)

        if result:
            if result[0][0] == 0:
                return False, f"Chat group `{chat_group_email}` doesn't exist."
            else:
                return True, ""
        else:
            return False, f"Chat group `{chat_group_email}` doesn't exist."


if __name__ == "__main__":
    uia = ChatGroupOperator()
    uia.get_all_chat_groups()
