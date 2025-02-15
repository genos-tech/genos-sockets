import enum


class PGConf(enum.Enum):
    host = "172.29.30.3"
    database = "chat_app"
    user = "postgres"
    password = "postgres"
    port = 5432

    tb_user_info = "USER_INFO"
    tb_chat_group = "CHAT_GROUP"
    tb_chat_group_member = "CHAT_GROUP_MEMBER"
    tb_chat_group_messages = "CHAT_GROUP_MESSAGES"
