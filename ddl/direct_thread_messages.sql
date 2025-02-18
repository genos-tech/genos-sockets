create table DIRECT_MESSAGE_THREAD_MESSAGES (
    dm_id integer,
    thread_id integer,
    sender_email varchar(1000),
    receiver_email varchar(1000),
    message_id integer,
    message_body text,
    sent_at timestamp,
    ingested_at timestamp,
    PRIMARY KEY (dm_id, thread_id, message_id)
);