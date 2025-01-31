import logging
import datetime
import pytz


# Define a custom logging format with JST time
class JSTFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        jst = pytz.timezone("Asia/Tokyo")
        dt = datetime.datetime.fromtimestamp(record.created, jst)
        return dt.strftime(datefmt if datefmt else "%Y-%m-%d %H:%M:%S")


class CustomLogger:
    # Configure logging
    @staticmethod
    def setup_logger():
        logger = logging.getLogger("my_logger")
        logger.setLevel(logging.DEBUG)  # Set log level

        # Create console handler
        ch = logging.StreamHandler()
        ch.setLevel(logging.DEBUG)

        # Create formatter with JST time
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
