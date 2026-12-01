import csv
from io import StringIO


def get_csv_rows(client, token, url):
    response = client.get(url, HTTP_AUTHORIZATION=f"Bearer {token}")
    f = StringIO(b"".join(response.streaming_content).decode("utf-8"))
    reader = csv.DictReader(f, delimiter=",")
    fieldnames = reader.fieldnames
    return fieldnames, list(reader), response


def validation_result_codes(runner):
    codes = []

    def _walk(node):
        if isinstance(node, dict):
            if "code" in node and "status" in node:
                codes.append(node["code"])
                return
            for value in node.values():
                _walk(value)
        elif isinstance(node, list):
            for value in node:
                _walk(value)

    _walk(runner.to_dict()["results"])
    return codes
