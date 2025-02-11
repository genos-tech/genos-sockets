create table CHAT_GROUP_MESSAGES (
    chat_group_email varchar(100),
    sender_email varchar(1000),
    sender_name varchar(1000),
    message_id integer,
    message_body text,
    sent_at timestamp,
    ingested_at timestamp,
    PRIMARY KEY(chat_group_email, message_id)
);