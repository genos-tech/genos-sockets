import sys

sys.path.append("..")

from conf.pg_config import PGConf
from utils.postgres import PostgresConnector


class ChatGroupMemberOperator:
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

    def check_user_existence(self, user_email):
        sql_query = (
            f"select count(*) from {PGConf.tb_user_info.value} where user_email = '{user_email}';"
        )
        result = self.connector.run_sql(sql_query)

        if result:
            if result[0][0] == 0:
                return False, f"User `{user_email}` doesn't exist."
            else:
                return True, ""
        else:
            return False, f"User `{user_email}` doesn't exist."

    def check_if_user_is_joining_chat_group(self, chat_group_email, user_email):
        sql_query = (
            f"select count(*) from {PGConf.tb_chat_group_member.value}"
            + f" where chat_group_email = '{chat_group_email}' and user_email = '{user_email}';"
        )
        result = self.connector.run_sql(sql_query)

        if result:
            if result[0][0] == 0:
                return False, f"User `{user_email}` does't join `{chat_group_email}` yet."
            else:
                return True, f"Found user`{user_email}` in `{chat_group_email}`."
        else:
            return False, f"User `{user_email}` does't join `{chat_group_email}` yet."

    def add_user_to_chat_group(self, chat_group_email: str, user_email: str, created_at: str):
        res, error_msg = self.check_chat_group_existence(chat_group_email)
        if res:
            res, error_msg = self.check_user_existence(user_email)
            if res:
                res, msg = self.check_if_user_is_joining_chat_group(
                    chat_group_email=chat_group_email, user_email=user_email
                )
                if res:
                    return False, msg
                else:
                    sql_query = (
                        f"insert into {PGConf.tb_chat_group_member.value} (chat_group_email, user_email, joined_at, ingested_at)"
                        + f" values ('{chat_group_email}', '{user_email}', '{created_at}', current_timestamp);"
                    )
                    self.connector.run_sql(sql_query, do_commit=True)
                return True, ""
            else:
                error_msg = f"User `{user_email}` doesn't exist"
                return False, error_msg
        else:
            return False, error_msg

    def delete_user_from_chat_group(self, chat_group_email: str, user_email: str):
        res, error_msg = self.check_chat_group_existence(chat_group_email)
        if res:
            res, error_msg = self.check_user_existence(user_email)
            if res:
                sql_query = f"delete from {PGConf.tb_chat_group_member.value} where chat_group_email = '{chat_group_email}' and user_email = '{user_email}';"
                self.connector.run_sql(sql_query, do_commit=True)
                return True, ""
            else:
                error_msg = f"User `{user_email}` doesn't exist"
                return False, error_msg
        else:
            return False, error_msg

    def fetch_my_chat_groups(self, user_email: str):
        my_chat_groups = []

        sql_query = (
            f"select chat_group_email, user_email from {PGConf.tb_chat_group_member.value}"
            + f" where user_email = '{user_email}'"
        )
        res = self.connector.run_sql(sql_query)

        if res:
            for r in res:
                my_chat_groups.append({"chat_group_email": r[0]})

        return my_chat_groups

    def fetch_other_chat_groups(self, user_email: str):
        other_chat_groups = []

        sql_query = (
            f"select chat_group_email from {PGConf.tb_chat_group_member.value}"
            + " where chat_group_email != (select chat_group_email from"
            + f" {PGConf.tb_chat_group_member.value} where user_email = '{user_email}')"
        )
        res = self.connector.run_sql(sql_query)

        if res:
            for r in res:
                other_chat_groups.append(r[0])

        return other_chat_groups


if __name__ == "__main__":
    uia = ChatGroupMemberOperator()
    uia.fetch_my_chat_groups(user_email="ken.kamiya@weikiy.tech")
