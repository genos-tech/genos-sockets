import sys

sys.path.append("..")

import typing as t
import traceback

from conf.pg_config import PGConf
from utils.postgres import PostgresConnector
from .chat_group import ChatGroupOperator
from logging import getLogger

logger = getLogger("my_logger").getChild("chat_group_member")


class ChatGroupMemberOperator:
    def __init__(self):
        self.connector = PostgresConnector()

    def check_if_user_is_joining_chat_group(
        self, chat_group_email: str, user_email: str
    ) -> tuple[int, str]:

        try:
            CGOP = ChatGroupOperator()
            chat_group_id, msg = CGOP.get_chat_group_id(chat_group_email=chat_group_email)
            if chat_group_id == -1:
                msg = f"Chat group `{chat_group_email}` doesn't exist to join"
                logger.error(msg)
                return -1, msg

            sql_query = (
                f"select count(*) from {PGConf.tb_chat_group_member.value}"
                + f" where chat_group_id = {chat_group_id} and attendee_email = '{user_email}';"
            )
            result = self.connector.run_sql(sql_query)

            if result:
                if result[0][0] == 0:
                    msg = f"User `{user_email}` does't join `{chat_group_email}` yet."
                    logger.debug(msg)
                    return chat_group_id, msg
                else:
                    msg = f"User`{user_email}` already exists in `{chat_group_email}`"
                    logger.debug(msg)
                    return -2, msg
            else:
                base_error_msg = "Unexpected error happened in check_if_user_is_joining_chat_group"
                logger.error(f"{base_error_msg}: result: {result}")
                return None, base_error_msg

        except Exception as e:
            base_error_msg = "Unexpected error happened in check_if_user_is_joining_chat_group"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def add_user_to_chat_group(
        self, chat_group_email: str, user_email: str, created_at: str
    ) -> tuple[int, str]:

        try:
            CGOP = ChatGroupOperator()
            chat_group_id, msg = CGOP.get_chat_group_id(chat_group_email=chat_group_email)
            if chat_group_id == -1:
                logger.error(f"Chat group `{chat_group_email}` doesn't exist to join")
                raise traceback.format_exc()

            chat_group_id, msg = self.check_if_user_is_joining_chat_group(
                chat_group_email=chat_group_email, user_email=user_email
            )

            if chat_group_id == -1:
                # chat_group_id doesn't exist
                return chat_group_id, msg
            elif chat_group_id == -2:
                # User is already joined the team
                return chat_group_id, msg
            else:
                # Add user to the chat group because the user doesn't join yet
                logger.debug(f"User `{user_email}` is joining `{chat_group_email}`")
                sql_query = (
                    f"insert into {PGConf.tb_chat_group_member.value}"
                    + f" (chat_group_id, attendee_email, joined_at, ingested_at)"
                    + f" values ({chat_group_id}, '{user_email}', '{created_at}', current_timestamp);"
                )
                self.connector.run_sql(sql_query, do_commit=True)
                return chat_group_id, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in add_user_to_chat_group"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def fetch_my_attending_chat_groups(self, user_email: str) -> tuple[t.List[str], str]:
        my_chat_groups = []

        sql_query = (
            f"select B.chat_group_email from {PGConf.tb_chat_group_member.value} as A"
            + f" left join {PGConf.tb_chat_group.value} as B"
            + f" on  A.chat_group_id = B.chat_group_id"
            + f" where A.attendee_email = '{user_email}'"
        )

        try:
            res = self.connector.run_sql(sql_query)

            if res:
                for r in res:
                    my_chat_groups.append(r[0])
            return my_chat_groups, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in fetch_my_attending_chat_groups"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg


if __name__ == "__main__":
    from utils.custom_logger import CustomLogger
    from utils.common import get_jst_now_millisec_str

    logger = CustomLogger.setup_logger()

    op = ChatGroupMemberOperator()

    res = op.check_if_user_is_joining_chat_group(
        chat_group_email="weikiy-group@weikiy.tech1",
        user_email="ken.kamiya@weikiy.tech",
    )
    print(res)

    res = op.add_user_to_chat_group(
        chat_group_email="weikiy-group@weikiy.tech1",
        user_email="ken.kamiya@weikiy.tech",
        created_at=get_jst_now_millisec_str(),
    )
    print(res)

    res = op.fetch_my_attending_chat_groups(user_email="ken.kamiya@weikiy.tech")
    print(res)
