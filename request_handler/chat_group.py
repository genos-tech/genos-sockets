import sys

sys.path.append("..")

import traceback

from conf.pg_config import PGConf
from utils.postgres import PostgresConnector

from logging import getLogger

logger = getLogger("my_logger").getChild("chat_group")


class ChatGroupOperator:
    def __init__(self):
        self.connector = PostgresConnector()

    def get_chat_group_id(self, chat_group_email: str) -> tuple[int, str]:
        sql_query = (
            f"select chat_group_id from {PGConf.tb_chat_group.value}"
            + f" where chat_group_email = '{chat_group_email}';"
        )

        try:
            result = self.connector.run_sql(sql_query)

            if result:
                if len(result[0]) > 1:
                    logger.error(f"Duplicated Chat Group exist: `{chat_group_email}`")
                    return None, ""
                else:
                    logger.debug(f"Chat Group exists: `{chat_group_email}`")
                    return int(result[0][0]), ""
            else:
                logger.warning(f"Chat Group doesn't exist: `{chat_group_email}`")
                return -1, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in get_chat_group_id"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def create_new_chat_group_id(self) -> tuple[int, str]:
        try:
            sql_query = f"select count(*) from {PGConf.tb_chat_group.value}"
            result = self.connector.run_sql(sql_query)
            return int(result[0][0]) + 1, ""
        except Exception as e:
            base_error_msg = "Unexpected error happened in create_new_chat_group_id"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def create_new_chat_group(
        self, chat_group_email: str, chat_group_name: str, owner_email: str, created_at: str
    ) -> tuple[int, str]:

        try:
            chat_group_id, msg = self.get_chat_group_id(chat_group_email)

            # Create New Chat Group
            if chat_group_id == -1:
                new_chat_group_id, msg = self.create_new_chat_group_id()

                sql_query = (
                    f"insert into {PGConf.tb_chat_group.value}"
                    + f" (chat_group_id, chat_group_email, chat_group_name, owner_email, created_at, ingested_at)"
                    + f" values ({new_chat_group_id}, '{chat_group_email}', '{chat_group_name}', '{owner_email}', '{created_at}', current_timestamp);"
                )

                self.connector.run_sql(sql_query, do_commit=True)
                logger.debug(f"New Chat Group created: `{chat_group_email}`")
                return new_chat_group_id, ""

            # Chat Group exists
            else:
                logger.warning(f"Chat Group `{chat_group_name}` already exist")
                return chat_group_id, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in create_new_chat_group"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def get_all_chat_groups(self):
        try:
            chat_groups = []

            sql_query = (
                f"select chat_group_email, chat_group_name from {PGConf.tb_chat_group.value}"
            )
            res = self.connector.run_sql(sql_query)

            if res:
                for r in res:
                    chat_groups.append({"chat_group_email": r[0], "chat_group_name": r[1]})
            else:
                logger.warning("No chat group exists")

            return chat_groups, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in get_all_chat_groups"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg


if __name__ == "__main__":
    from utils.custom_logger import CustomLogger
    from utils.common import get_jst_now_millisec_str

    logger = CustomLogger.setup_logger()

    op = ChatGroupOperator()
    res = op.get_chat_group_id(chat_group_email="weikiy-group-2@weikiy.tech1")
    print(res)

    res = op.create_new_chat_group_id()
    print(res)

    res = op.get_all_chat_groups()
    print(res)

    # params = {
    #     "chat_group_email": "weikiy-group-2@weikiy.tech1",
    #     "chat_group_name": "weikiy-group-2",
    #     "owner_email": "hello.weikiy@weikiy.tech1",
    #     "created_at": get_jst_now_millisec_str(),
    # }
    # res = op.create_new_chat_group(**params)
    # print(res)
