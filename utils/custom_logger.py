import datetime
import logging
import os
import sys

import pytz


# Define a custom logging format with JST time
class JSTFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        jst = pytz.timezone("Asia/Tokyo")
        dt = datetime.datetime.fromtimestamp(record.created, jst)
        return dt.strftime(datefmt if datefmt else "%Y-%m-%d %H:%M:%S")


class CustomLogger:
    @staticmethod
    def setup_logger():
        level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
        level = getattr(logging, level_name, logging.INFO)

        logger = logging.getLogger("my_logger")
        logger.setLevel(level)

        # Avoid adding multiple handlers
        if not logger.handlers:
            ch = logging.StreamHandler(sys.stdout)
            ch.setLevel(level)

            formatter = JSTFormatter(
                "[%(asctime)s] %(levelname)s: %(message)s", "%Y-%m-%d %H:%M:%S %Z"
            )
            ch.setFormatter(formatter)

            logger.addHandler(ch)

        return logger


if __name__ == "__main__":
    logger = CustomLogger.setup_logger()
    logger.info("This is an info log.")
    logger.error("This is an error log.")
