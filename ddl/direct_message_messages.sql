create table DIRECT_MESSAGES (
    dm_id varchar(100),
    sender_email varchar(1000),
    receiver_email varchar(1000),
    message_id integer,
    message_body text,
    sent_at timestamp,
    ingested_at timestamp,
    PRIMARY KEY(dm_id, message_id)
);