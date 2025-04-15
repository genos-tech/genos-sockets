import requests

BASEURL = "http://192.168.10.13:8890/api/v2"


def http_request_with_token(
    method: str, url: str, data: dict, access_token: str, headers: dict = None
):
    """
    Sends an HTTP POST request with an access token for authentication.

    :param url: The endpoint URL to send the POST request to.
    :param data: The payload to send in the request body (as a dictionary).
    :param access_token: The access token for authorization.
    :param headers: Optional additional headers.
    :return: Response object.
    """
    if headers is None:
        headers = {}

    # Add Authorization header
    headers["Authorization"] = f"Bearer {access_token}"
    headers["Content-Type"] = "application/json"

    try:
        if method == "GET":
            response = requests.get(url, json=data, headers=headers)
            response.raise_for_status()
            return response.json()
        elif method == "POST":
            response = requests.post(url, json=data, headers=headers)
            response.raise_for_status()
            return response.json()
        elif method == "PUT":
            pass
        elif method == "DELETE":
            pass
        else:
            raise f"Unexpected request type: {method}"
    except requests.exceptions.RequestException as e:
        return {"error": str(e)}


if __name__ == "__main__":
    method = "GET"
    url = f"{BASEURL}/gm/getHistory/"
    queries = {"user_email": "ken@origin.tech"}
    data = {}

    method = "POST"
    url = f"{BASEURL}/user/signin/"
    data = {"email": "ken@origin.tech", "password": "password"}
    queries = {}

    q = []
    for k, v in queries.items():
        q.append(f"{k}={v}")

    if q != []:
        url += "?{}".format("&".join(q))

    access_token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJ0b2tlbl90eXBlIjoiYWNjZXNzIiwiZXhwIjoxNzQyNjMwMzU1LCJpYXQiOjE3NDI1NDM5NTUsImp0aSI6IjdiMTdiOWZiZTVlYjQzMTliOTY0NTJiMDU0NzVhYmEzIiwidXNlcl9pZCI6IjMyNjJjNjhjLWZiYTMtNDE5ZS1hYTQwLTVlYmY5NDM4ZDU4NiIsInVzZXJuYW1lIjoiS2VuIiwiZW1haWwiOiJrZW5Ab3JpZ2luLnRlY2giLCJwcm9maWxlX2ltYWdlX3VybCI6IiIsInN0YXR1cyI6Im9mZmxpbmUifQ.1sHNFB3Hgh0RE3TwKx-8Ekcy4FmPySnkomezS4YzP2o"

    print("url:", url)
    response = http_request_with_token(method, url, data, access_token)
    print(response)
