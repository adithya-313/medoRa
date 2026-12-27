-- The cloud's side for Electric and PowerSync.
CREATE TABLE bills (id text PRIMARY KEY, paise integer NOT NULL);
CREATE TABLE lines (id text PRIMARY KEY, bill text NOT NULL, batch text NOT NULL, units integer NOT NULL);
CREATE PUBLICATION powersync FOR TABLE bills, lines;
CREATE DATABASE powersync_storage;
