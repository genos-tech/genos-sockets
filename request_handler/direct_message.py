import sys

sys.path.append("..")

import typing as t
import traceback

from conf.pg_config import PGConf
from utils.postgres import PostgresConnector

from logging import getLogger

logger = getLogger("my_logger").getChild("direct_message")


class DMOperator:
    def __init__(self):
        self.connector = PostgresConnector()

    def get_dm_id(self, user_1_email: str, user_2_email: str) -> tuple[int, str]:
        try:
            sql_query = (
                f"select dm_id from {PGConf.tb_direct_message.value}"
                + f" where (user_1_email = '{user_1_email}' and  user_2_email = '{user_2_email}')"
                + f" or (user_1_email = '{user_2_email}' and  user_2_email = '{user_1_email}');"
            )

            result = self.connector.run_sql(sql_query)

            if result:
                if len(result[0]) > 1:
                    base_error_msg = "Duplicated DM exist"
                    logger.error(f"{base_error_msg}: `{user_1_email}` and `{user_2_email}`")
                    return None, ""
                else:
                    logger.debug(f"DM exists: `{user_1_email}` and `{user_2_email}`")
                    return int(result[0][0]), ""
            else:
                logger.warning(f"DM doesn't exist: `{user_1_email}` and `{user_2_email}`")
                return -1, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in get_dm_id"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def _create_new_dm_id(self) -> tuple[int, str]:
        try:
            sql_query = f"select count(*) from {PGConf.tb_direct_message.value}"
            result = self.connector.run_sql(sql_query)
            return int(result[0][0]) + 1, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in _create_new_dm_id"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def create_new_dm(
        self, user_1_email: str, user_2_email: str, created_at: str
    ) -> tuple[int, str]:
        try:
            dm_id, msg = self.get_dm_id(user_1_email, user_2_email)

            # Create new DM
            if dm_id == -1:
                new_dm_id, msg = self._create_new_dm_id()
                sql_query = (
                    f"insert into {PGConf.tb_direct_message.value}"
                    + " (dm_id, user_1_email, user_2_email, created_at, ingested_at)"
                    + f" values ({new_dm_id}, '{user_1_email}', '{user_2_email}', '{created_at}', current_timestamp);"
                )

                self.connector.run_sql(sql_query, do_commit=True)
                logger.debug(f"New DM created for `{user_1_email}` and `{user_2_email}`")
                return new_dm_id, ""
            # DM exists
            else:
                return dm_id, ""
        except Exception as e:
            base_error_msg = "Unexpected error happened in create_new_dm"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg

    def fetch_my_attending_dms(self, user_email: str) -> tuple[t.List[str], str]:
        my_dms = []

        sql_query =f"""with my_dm_ids as (
    select
        dm_id
    from
        {PGConf.tb_direct_message.value}
    where
        '{user_email}' in (user_1_email, user_2_email)
)
select
    CASE WHEN user_1_email = '{user_email}' THEN user_2_email
        ELSE user_1_email END
        AS my_dm
from
    {PGConf.tb_direct_message.value}
where
    dm_id in (select dm_id from my_dm_ids)
;"""

        try:
            res = self.connector.run_sql(sql_query)

            if res:
                for r in res:
                    my_dms.append(r[0])
            return my_dms, ""

        except Exception as e:
            base_error_msg = "Unexpected error happened in fetch_my_attending_chat_groups"
            logger.error(f"{base_error_msg}: {e}")
            return None, base_error_msg


if __name__ == "__main__":
    from utils.custom_logger import CustomLogger

    logger = CustomLogger.setup_logger()

    op = DMOperator()
    user_1_email = "ken.kamiya@weikiy.tech"
    user_2_email = "kentaro.kamiya@weikiy.tech"
    # res = op.create_new_dm(user_1_email=user_2_email, user_2_email=user_1_email)
    res = op.get_dm_id(user_1_email=user_2_email, user_2_email=user_1_email)
    print(res)
