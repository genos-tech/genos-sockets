create table CHAT_GROUP (
    chat_group_id integer,
    chat_group_email varchar(100),
    chat_group_name varchar(100),
    owner_email varchar(1000),
    created_at timestamp,
    ingested_at timestamp,
    PRIMARY KEY (chat_group_id)
);