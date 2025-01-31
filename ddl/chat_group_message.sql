create table CHAT_GROUP_MESSAGES (
    chat_group_id varchar(100),
    sender_id varchar(1000),
    sender_name varchar(1000),
    message_id integer,
    message_body text,
    sent_at timestamp,
    ingested_at timestamp,
    PRIMARY KEY(chat_group_id, sent_at)
);