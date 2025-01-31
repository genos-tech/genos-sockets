create table CHAT_GROUP (
    chat_group_id varchar(100) primary key,
    is_personal BOOLEAN NOT NULL,
    owner_email varchar(1000),
    created_at timestamp,
    ingested_at timestamp
);