#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


DETAILS = Path("details.toml")
GITHUB_API = "https://api.github.com/"


class GitHubAPIError(Exception):
    pass


class GitHubRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.get_method() == "GET" and newurl.startswith(GITHUB_API):
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        return None


class GitHubAPI:
    def __init__(self, repo, token):
        if not token.isascii() or not token.isprintable() or " " in token:
            raise GitHubAPIError("В GITHUB_TOKEN ожидается токен без пробельных символов.")
        self.issues_url = f"{GITHUB_API}repos/{repo}/issues"
        self.opener = build_opener(GitHubRedirectHandler())
        self.headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2026-03-10",
        }

    def request(self, url, payload=None):
        if not url.startswith(GITHUB_API):
            raise GitHubAPIError("GitHub вернул ссылку за пределами api.github.com.")
        headers = self.headers.copy()
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(url, data=data, headers=headers)
        try:
            with self.opener.open(request, timeout=30) as response:
                return json.load(response), response.headers.get("Link", "")
        except HTTPError as error:
            error.close()
            raise GitHubAPIError(f"GitHub вернул HTTP {error.code}.") from error
        except (URLError, TimeoutError) as error:
            raise GitHubAPIError("Не удалось выполнить запрос к GitHub.") from error
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise GitHubAPIError("GitHub вернул некорректный JSON.") from error

    def existing_titles(self):
        titles = set()
        url = f"{self.issues_url}?state=all&per_page=100"
        while url:
            issues, links = self.request(url)
            if not isinstance(issues, list):
                raise GitHubAPIError("В ответе GitHub ожидался список задач.")
            titles.update(issue["title"] for issue in issues if "pull_request" not in issue)
            next_page = re.search(r'<([^>]+)>;\s*rel="next"', links)
            url = next_page.group(1) if next_page else None
        return titles

    def create_issue(self, title, question):
        issue, _ = self.request(self.issues_url, {"title": title, "body": question + "\n"})
        if not isinstance(issue, dict) or not isinstance(issue.get("html_url"), str):
            raise GitHubAPIError("В ответе GitHub отсутствует ссылка на созданную задачу.")
        print(issue["html_url"], flush=True)


def github_repository():
    try:
        origin = subprocess.check_output(
            ["git", "remote", "get-url", "origin"],
            encoding="utf-8",
        ).strip()
    except FileNotFoundError:
        sys.exit("Установите Git или укажите репозиторий через --repo OWNER/REPO.")
    except subprocess.CalledProcessError:
        sys.exit("Не удалось прочитать origin из текущего каталога. Укажите --repo OWNER/REPO.")

    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
        r"([A-Za-z0-9-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?",
        origin,
        flags=re.IGNORECASE,
    )
    if match is None:
        sys.exit("Укажите в origin URL репозитория github.com по HTTPS или SSH либо передайте --repo OWNER/REPO.")
    return match.group(1)


def main():
    parser = argparse.ArgumentParser(
        description="Создать GitHub Issues по вопросам из details.toml.",
        epilog="Если задан GITHUB_TOKEN, --apply обращается к GitHub REST API без gh.",
    )
    parser.add_argument(
        "--repo",
        metavar="OWNER/REPO",
        help="репозиторий на GitHub, по умолчанию origin из текущего каталога",
    )
    parser.add_argument("--apply", action="store_true", help="создать issues; по умолчанию вывести предпросмотр")
    args = parser.parse_args()
    if args.repo is not None and not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("--repo должен иметь формат OWNER/REPO")
    repo = args.repo if args.repo is not None else github_repository()

    with DETAILS.open("rb") as file:
        questions = tomllib.load(file)["sections"]["sections"]
    if not isinstance(questions, list) or not questions or any(
        not isinstance(question, str) or not question.strip() for question in questions
    ):
        parser.error("В details.toml ожидается непустой список формулировок вопросов")

    print(f"Репозиторий — {repo}", flush=True)
    token = os.environ.get("GITHUB_TOKEN")
    api = GitHubAPI(repo, token) if args.apply and token else None
    if api is not None:
        existing_titles = api.existing_titles()
    elif args.apply:
        if shutil.which("gh") is None:
            parser.exit(1, "Задайте GITHUB_TOKEN или установите GitHub CLI (gh) и выполните gh auth login.\n")
        existing_titles = set(subprocess.check_output(
            [
                "gh", "api", "--hostname", "github.com", "--paginate",
                f"repos/{repo}/issues?state=all&per_page=100",
                "--jq", ".[] | select(has(\"pull_request\") | not) | .title",
            ],
            encoding="utf-8",
        ).splitlines())

    for number, question in enumerate(questions, start=1):
        title = f"Вопрос {number}"
        if not args.apply:
            print(f"{title} — {question}")
        elif title in existing_titles:
            print(f"{title} — уже есть", flush=True)
        else:
            print(f"{title} — {question}", flush=True)
            if api is not None:
                api.create_issue(title, question)
                continue
            subprocess.run(
                [
                    "gh", "issue", "create", "--repo", f"github.com/{repo}",
                    "--title", title, "--body-file", "-",
                ],
                input=question + "\n",
                encoding="utf-8",
                check=True,
            )


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError:
        sys.exit("Команда gh завершилась с ошибкой. После её устранения можно повторить запуск.")
    except GitHubAPIError as error:
        sys.exit(f"Ошибка GitHub REST API. {error} После её устранения можно повторить запуск.")
    except (OSError, KeyError, tomllib.TOMLDecodeError) as error:
        sys.exit(f"Ошибка при подготовке issues: {error}")
