create table CHAT_GROUP_MEMBER (
    chat_group_id varchar(100),
    user_email varchar(1000),
    joined_at timestamp,
    ingested_at timestamp,
    PRIMARY KEY(chat_group_id, user_email)
);