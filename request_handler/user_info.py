import sys

sys.path.append("..")

import typing as t
import traceback
from conf.pg_config import PGConf
from utils.postgres import PostgresConnector
from logging import getLogger

logger = getLogger("my_logger").getChild("user_info")


class UserInfoOperator:
    def __init__(self):
        self.connector = PostgresConnector()

    def check_user_existence(self, user_email: str) -> tuple[bool, str]:
        try:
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
                base_error_msg = "Unexpected error happened in user existence check"
                logger.error(base_error_msg)
                return None, base_error_msg

        except Exception as e:
            base_error_msg = "Unexpected error happened in check_user_existence"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def authorize_user(self, user_email: str, user_password: str) -> tuple[bool, str]:
        try:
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

        except Exception as e:
            base_error_msg = "Unexpected error happened in authorize_user"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def create_user(
        self, user_email: str, user_password: str, user_name: str, created_at: str
    ) -> tuple[bool, str]:
        try:
            res, error_msg = self.check_user_existence(user_email)

            # Already exist
            if res:
                msg = f"User `{user_email}` already exist"
                logger.debug(msg)
                return False, msg
            # Create new
            else:
                sql_query = (
                    f"insert into {PGConf.tb_user_info.value} (user_email, user_password, user_name, created_at, ingested_at)"
                    + f" values ('{user_email}', '{user_password}', '{user_name}', '{created_at}', current_timestamp);"
                )

                res = self.connector.run_sql(sql_query, do_commit=True)

                if res is None:
                    logger.debug(f"New user created: {user_email}")
                    return True, ""
                else:
                    base_error_msg = "Unexpected things happened in user creation"
                    logger.error(base_error_msg)
                    return None, base_error_msg

        except Exception as e:
            base_error_msg = "Unexpected error happened in create_user"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def get_all_users(self) -> tuple[t.List[t.Dict[str, str]], str]:
        try:
            all_users = []
            sql_query = f"select user_name, user_email from {PGConf.tb_user_info.value}"
            res = self.connector.run_sql(sql_query)

            if res:
                for r in res:
                    all_users.append(
                        {
                            "user_name": str(r[0]),
                            "user_email": str(r[1]),
                            "avatar_img_path": f"/path/to/{r[1]}",
                        }
                    )

            return all_users, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in get_all_users"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def get_user_name_from_email(self, user_email: str) -> tuple[str, str]:
        try:
            res, msg = self.check_user_existence(user_email=user_email)
            if res:

                sql_query = f"select user_name from {PGConf.tb_user_info.value} where user_email = '{user_email}'"
                res = self.connector.run_sql(sql_query)

                if res:
                    return res[0][0], ""
                else:
                    base_error_msg = "Unexpected things happened in user creation"
                    logger.error(f"{base_error_msg}: {res}")
                    return None, base_error_msg
            else:
                logger.error(msg)
                return None, msg
        except Exception as e:
            base_error_msg = "Unexpected error happened in get_user_name_from_email"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg


if __name__ == "__main__":
    from utils.custom_logger import CustomLogger
    from utils.common import get_jst_now_millisec_str

    logger = CustomLogger.setup_logger()

    op = UserInfoOperator()
    # params = {
    #     "user_email": "hello.weikiy@weikiy.tech1",
    #     "user_password": "password",
    #     "user_name": "weikiy",
    #     "created_at": get_jst_now_millisec_str(),
    # }
    # res = op.create_user(**params)
    # print(res)

    # res = op.check_user_existence(user_email="hello.weikiy@weikiy.tech1")
    # print(res)

    # res = op.get_all_users()
    # print(res)

    res = op.get_user_name_from_email(user_email="hello.wikiy@weikiy.tech1")
    print(res)


    data = [
    {
        "chat_group_email": "hello.weikiy@weikiy.tech",
        "chat_group_name": "Weikiy",
        "is_dm": True,
        "messages": [
            {
                "message_id": "1",
                "content": "Welcome to Weikiy",
                "sender": {
                    "user_email": "hello.weikiy@weikiy.tech",
                    "user_name": "Weikiy",
                    "avatar_img_path": "/path/to/user/hello.weikiy@weikiy.tech.jpg",
                },
                "ts_sent": "2025-02-17 15:08:08.173980",
            }
        ],
        "ts_last_message": "2025-02-17 15:08:08.173980",
    }
]
