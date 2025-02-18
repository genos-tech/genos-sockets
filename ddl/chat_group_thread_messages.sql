create table CHAT_GROUP_THREAD_MESSAGES (
    chat_group_id integer,
    thread_id integer,
    message_id integer,
    message_body text,
    sender_email varchar(1000),
    sent_at timestamp,
    ingested_at timestamp,
    PRIMARY KEY (chat_group_id, thread_id, message_id)
);
