import logging
import psycopg2

from conf.pg_config import PGConf

logger = logging.getLogger(__name__)


class PostgresConnector:
    pg_config = {
        "host": PGConf.host.value,
        "database": PGConf.database.value,
        "user": PGConf.user.value,
        "password": PGConf.password.value,
        "port": PGConf.port.value,
    }

    def __init__(self):
        """
        Initialize the PostgresConnector with database connection details.

        :param host: The hostname of the PostgreSQL server
        :param database: The name of the database
        :param user: The username for authentication
        :param password: The password for authentication
        :param port: The port number (default is 5432)
        """
        self.host = self.pg_config["host"]
        self.database = self.pg_config["database"]
        self.user = self.pg_config["user"]
        self.password = self.pg_config["password"]
        self.port = self.pg_config["port"]
        self.connection = None

    def _connect(self):
        """
        Establish a connection to the PostgreSQL database.

        :raises psycopg2.Error: If the connection fails
        """
        try:
            self.connection = psycopg2.connect(
                host=self.host,
                database=self.database,
                user=self.user,
                password=self.password,
                port=self.port,
            )
        except psycopg2.Error as e:
            logger.error(f"Error connecting to the database: {e}")
            raise

    def _get_cursor(self):
        """
        Return a cursor object for executing queries.

        :return: A psycopg2 cursor object
        :raises psycopg2.Error: If the connection is not established
        """
        if self.connection is None:
            raise psycopg2.Error("Database connection is not established.")
        return self.connection.cursor()

    def _execute_query(self, query, params=None, max_retry_count=5):
        """
        Execute a query using the database cursor.

        :param query: The SQL query to execute
        :param params: Optional parameters for the query
        :return: Query result if applicable
        :raises psycopg2.Error: If query execution fails
        """

        try:
            with self._get_cursor() as cursor:
                logger.info(f"query: {query}")
                cursor.execute(query, params)
                if cursor.description:  # Check if the query returns data
                    return cursor.fetchall()
        except psycopg2.Error as e:
            logger.error(f"Error executing query: {e}")
            raise

    def _commit(self):
        if self.connection is None:
            raise psycopg2.Error("Database connection is not established.")
        else:
            try:
                self.connection.commit()
            except psycopg2.Error as e:
                logger.error(f"Error to commit the transaction: {e}")
                raise

    def _close(self):
        """
        Close the database connection.

        :raises psycopg2.Error: If closing the connection fails
        """
        if self.connection:
            try:
                self.connection.close()
            except psycopg2.Error as e:
                logger.error(f"Error closing the connection: {e}")
                raise

    def _query_check(self, sql_query: str) -> str:
        if sql_query[-1] != ";":
            return sql_query + ";"
        else:
            return sql_query

    def run_sql(self, sql_query: str, do_commit: bool = False):
        try:
            self._connect()
            result = self._execute_query(self._query_check(sql_query))
            if do_commit:
                self._commit()
            if result:
                return result
        except Exception as e:
            logger.error(f"An error occurred: {e}")
            raise
        finally:
            self._close()


# Example usage:
if __name__ == "__main__":
    config = {
        "host": "localhost",
        "database": "chat_app",
        "user": "postgres",
        "password": "postgres",
        "port": 5432,
    }

    connector = PostgresConnector(**config)

    try:
        connector._connect()
        result = connector._execute_query("SELECT version();")
        if result:
            logger.info(result)
    except Exception as e:
        logger.error(f"An error occurred: {e}")
    finally:
        connector._close()
