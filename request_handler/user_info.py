import sys

sys.path.append("..")

from conf.pg_config import PGConf
from utils.postgres import PostgresConnector


class UserInfoOperator:
    def __init__(self):
        self.connector = PostgresConnector()

    def check_user_existence(self, user_email):
        sql_query = (
            f"select count(*) from {PGConf.tb_user_info.value}"
            + f" where user_email = '{user_email}';"
        )
        result = self.connector.run_sql(sql_query)

        if result:
            if result[0][0] == 0:
                return False, f"User `{user_email}` doesn't exist."
            else:
                return True, f"User `{user_email}` exist."
        else:
            return False, f"User `{user_email}` doesn't exist."

    def authorize_user(self, user_email, user_password):
        sql_query = (
            f"select count(*) from {PGConf.tb_user_info.value}"
            + f" where user_email = '{user_email}' and user_password = '{user_password}';"
        )
        result = self.connector.run_sql(sql_query)

        if result:
            if result[0][0] == 0:
                return False, f"email or password is wrong."
            else:
                return True, ""
        else:
            return False, f"email or password is wrong."

    def create_user(self, user_email: str, user_password: str, user_name: str, created_at: str):
        res, error_msg = self.check_user_existence(user_email)
        if res:
            msg = f"User `{user_email}` already exist"
            return False, msg
        else:
            sql_query = (
                f"insert into {PGConf.tb_user_info.value} (user_email, user_password, user_name, created_at, ingested_at)"
                + f" values ('{user_email}', '{user_password}', '{user_name}', '{created_at}', current_timestamp);"
            )
            self.connector.run_sql(sql_query, do_commit=True)
            return True, ""

    def get_all_users(self):
        all_users = []

        sql_query = f"select user_name, user_email from {PGConf.tb_user_info.value}"
        res = self.connector.run_sql(sql_query)

        if res:
            for r in res:
                all_users.append(
                    {"user_name": r[0], "user_email": r[1], "avatar_img_path": f"/path/to/{r[1]}"}
                )

        return all_users

    def get_user_name_from_email(self, user_email):
        sql_query = (
            f"select user_name from {PGConf.tb_user_info.value} where user_email = '{user_email}'"
        )
        res = self.connector.run_sql(sql_query)

        if res:
            return res[0][0]
        else:
            return None


if __name__ == "__main__":
    uia = UserInfoOperator()
    res = uia.get_all_users()
    print(res)
