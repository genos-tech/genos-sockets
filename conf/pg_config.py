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
    tb_chat_group_thread_messages = "CHAT_GROUP_THREAD_MESSAGES"
    tb_direct_message = "DIRECT_MESSAGE"
    tb_direct_message_messages = "DIRECT_MESSAGE_MESSAGES"
    tb_direct_message_thread_messages = "DIRECT_MESSAGE_THREAD_MESSAGES"
