create table CHAT_GROUP (
    chat_group_email varchar(100) primary key,
    chat_group_name varchar(100),
    is_dm BOOLEAN NOT NULL,
    owner_email varchar(1000),
    created_at timestamp,
    ingested_at timestamp
);