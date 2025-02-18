create table DIRECT_MESSAGE (
    dm_id integer,
    user_1_email varchar(1000),
    user_2_email varchar(1000),
    created_at timestamp,
    ingested_at timestamp,
    PRIMARY KEY (dm_id)
);