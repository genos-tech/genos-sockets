create table DIRECT_MESSAGE (
    dm_id varchar(100),
    user_1_email varchar(1000),
    user_2_email varchar(1000),
    ingested_at timestamp,
    PRIMARY KEY(dm_id)
);