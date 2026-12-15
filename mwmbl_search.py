# SPDX-License-Identifier: GPL-2.0-or-later
"""Internal, single-request worker for Mwmbl's anonymous search API."""
import http.client
import json
from pathlib import Path
import ssl
import sys
from urllib.parse import urlencode

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import research


HOST = "api.mwmbl.org"
MAX_RESPONSE = 1024 * 1024
USER_AGENT = f"RestrictedWebResearch/{research.VERSION} (+https://github.com/Theskr142/restricted-web-research)"


def fetch(query):
    """Send one encoded parameter to a fixed HTTPS endpoint. Never follow links."""
    path = "/api/v2/search/?" + urlencode({"q": query})
    connection = http.client.HTTPSConnection(HOST, context=ssl.create_default_context())
    try:
        connection.request("GET", path, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
        with connection.getresponse() as response:
            if response.status == 429:
                raise research.ResearchError("Mwmbl request limit reached. Wait before trying again.")
            if response.status in (400, 414, 422):
                raise research.ResearchError("Mwmbl rejected this query. Try fewer search terms.")
            if response.status != 200:
                raise research.ResearchError(f"Mwmbl returned HTTP {response.status}. No results released.")
            if response.headers.get_content_type() != "application/json":
                raise ValueError
            size = response.getheader("Content-Length")
            if size is not None and int(size) > MAX_RESPONSE:
                raise research.ResearchError("Mwmbl response exceeded the size limit.")
            body = response.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise research.ResearchError("Mwmbl response exceeded the size limit.")
            if size is not None and int(size) != len(body):
                raise ValueError
            return json.loads(body.decode("utf-8"))
    finally:
        connection.close()


def excerpt(text, limit):
    if text is None:
        return ""
    text = " ".join(research.answer_text(text).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "\u2026"


def results(body, query):
    """Keep only source metadata, in provider order, with one row per HTTPS URL."""
    if (not isinstance(body, dict) or not isinstance(body.get("results"), list)
            or body.get("query") != query or "error" in body):
        raise ValueError
    rows, seen = [], set()
    skipped = False
    for item in body["results"]:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            raise ValueError
        try:
            url = research.answer_text(item["url"])
            research.citation(url)
        except ValueError:
            skipped = True
            continue
        if url in seen:
            continue
        title = excerpt(item.get("title"), research.TITLE_CHARS)
        snippet = excerpt(item.get("content"), research.SNIPPET_CHARS)
        if not title or len(url) > research.URL_CHARS:
            skipped = True
            continue
        seen.add(url)
        rows.append({"title": title, "snippet": snippet, "source_url": url})
        if len(rows) == research.MWMBL_RESULTS:
            break

    limits = ["Mwmbl supplied search excerpts. The linked pages were not opened or verified."]
    if not rows:
        limits.append("No usable HTTPS results. Try a shorter query or different keywords.")
    elif skipped:
        limits.append("Some entries lacked a usable title or HTTPS link and were omitted.")
    return {"results": rows, "limitations": limits}


def main():
    try:
        question = sys.stdin.buffer.read(4 * research.MWMBL_QUERY_CHARS + 1).decode("utf-8")
        research.validate_question(question, "mwmbl")
        query = " ".join(question.split())
        if sys.argv[1:] == ["--self-test"]:
            data = {"query": query, "results": [
                {"url": "https://example.org/", "title": query, "content": "Offline fixture"}]}
        elif len(sys.argv) == 1:
            data = fetch(query)
        else:
            raise research.ResearchError("Unexpected search worker options.")
        output = results(data, query)
    except research.ResearchError as exc:
        message = str(exc)
    except ssl.SSLError:
        message = "Could not establish a trusted HTTPS connection to Mwmbl."
    except (OSError, http.client.HTTPException):
        message = "Could not reach Mwmbl. Check the internet connection and try again."
    except (TypeError, ValueError, RecursionError):
        message = "Unexpected Mwmbl response. No results released."
    else:
        print(json.dumps(output))
        return 0
    print(json.dumps({"error": message}), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
