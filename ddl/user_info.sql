create table USER_INFO (
    user_email varchar(1000) primary key,
    user_password varchar(100),
    user_name varchar(1000),
    created_at timestamp,
    ingested_at timestamp
);
