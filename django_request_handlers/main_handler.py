import requests
from enum import Enum
from pprint import pprint

from utils.custom_logger import CustomLogger
from config.config import DJANGO_BASEURL

logger = CustomLogger.setup_logger()


class methodType(Enum):
    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    DELETE = "DELETE"


def _sanitize_url(url):
    _url = url[1:] if url[0] == "/" else url
    return _url if _url[-1] == "/" else _url + "/"


def http_request_with_token(
    access_token: str,
    method: methodType,
    url: str,
    queries: dict = None,
    data: dict = None,
    headers: dict = None,
    print_response: bool = False,
):
    """
    Sends an HTTP POST request with an access token for authentication.

    :param base_url: The endpoint URL to send the POST request to.
    :param data: The payload to send in the request body (as a dictionary).
    :param access_token: The access token for authorization.
    :param headers: Optional additional headers.
    :return: Response object.
    """

    if queries is None:
        queries = {}
    if data is None:
        data = {}
    if headers is None:
        headers = {}

    # Add Authorization header
    headers["Authorization"] = f"Bearer {access_token}"
    headers["Content-Type"] = "application/json"

    sanitized_url = f"{DJANGO_BASEURL}/{_sanitize_url(url)}"
    q = []
    for k, v in queries.items():
        q.append(f"{k}={v}")

    if q != []:
        sanitized_url += "?{}".format("&".join(q))

    try:
        logger.debug("[{}] {}".format(method, sanitized_url))
        logger.debug("[{}] queries: {}".format(method, queries))
        logger.debug("[{}] data: {}".format(method, data))
        match method:
            case methodType.GET:
                response = requests.get(sanitized_url, json=data, headers=headers)
            case methodType.POST:
                response = requests.post(sanitized_url, json=data, headers=headers)
            case methodType.PUT:
                response = requests.put(sanitized_url, json=data, headers=headers)
            case methodType.DELETE:
                response = requests.delete(sanitized_url, json=data, headers=headers)
            case _:
                raise ValueError(f"Unexpected request type: {method}")

        response.raise_for_status()

        if print_response:
            logger.debug("Response:")
            pprint(response.json())

        return response.json()

    except requests.exceptions.RequestException as e:
        return {"error": str(e)}
