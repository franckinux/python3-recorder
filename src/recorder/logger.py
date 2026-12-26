import importlib
import logging
from logging import StreamHandler
import sys

# configure root logger
logger = logging.getLogger()
stream_handler = StreamHandler(stream=sys.stdout)
logger.addHandler(stream_handler)
logger.setLevel(logging.DEBUG)

formatter = logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s")
stream_handler.setFormatter(formatter)


def _set_loggers_level(config_loggers: dict):
    # set log level of modules logger
    for log in config_loggers:
        module = log["module"]
        level = log["level"]
        try:
            importlib.import_module(module)
        except ModuleNotFoundError:
            logger.warning(f"module {module} not found")
            continue

        if module in logging.Logger.manager.loggerDict.keys():
            logging.getLogger(module).setLevel(level)
        else:
            raise Exception("incorrect type")


def init(loggers: dict):
    _set_loggers_level(loggers)


def close():
    pass
