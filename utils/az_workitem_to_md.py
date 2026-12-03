#!/usr/bin/env python3
r"""Fetch an Azure DevOps work item with `az` and print it as Markdown.

Supported URLs:
  https://dev.azure.com/{org}/{project}/_workitems/edit/{id}
  https://{org}.visualstudio.com/{project}/_workitems/edit/{id}

Only read-only az commands are run. Credentials are never handled here; the
user's existing `az login` session is used.

Exit codes: 0 ok (Markdown on stdout), 1 failure (message on stdout, starting
with "error:").
"""

import argparse
import html
import json
import os
import re
import subprocess
import sys
from html.parser import HTMLParser
from urllib.parse import unquote, urlparse

AZ_TIMEOUT = 120


class Failure(Exception):
    pass


def parse_url(url):
    u = urlparse(url.strip())
    host = (u.hostname or "").lower()
    parts = [unquote(p) for p in u.path.split("/") if p]
    if u.scheme != "https":
        raise Failure("only https URLs are supported")
    if host == "dev.azure.com":
        if len(parts) < 1:
            raise Failure("missing organization in URL")
        org, rest = parts[0], parts[1:]
        org_url = f"https://dev.azure.com/{org}"
    elif host.endswith(".visualstudio.com"):
        org = host[: -len(".visualstudio.com")]
        rest = parts
        org_url = f"https://{org}.visualstudio.com"
    else:
        raise Failure(f"unsupported host '{host}'")
    if len(rest) != 4 or rest[1:3] != ["_workitems", "edit"] or not rest[3].isdigit():
        raise Failure(
            "unsupported URL format, expected "
            "https://dev.azure.com/{org}/{project}/_workitems/edit/{id} or "
            "https://{org}.visualstudio.com/{project}/_workitems/edit/{id}"
        )
    return org_url, rest[0], int(rest[3])


def run_az(args):
    try:
        p = subprocess.run(
            ["az", *args, "-o", "json"],
            capture_output=True,
            text=True,
            timeout=AZ_TIMEOUT,
            stdin=subprocess.DEVNULL,
            # never let az auto-install extensions
            env={**os.environ, "AZURE_EXTENSION_USE_DYNAMIC_INSTALL": "no"},
        )
    except subprocess.TimeoutExpired:
        raise Failure(f"az timed out after {AZ_TIMEOUT}s")
    except OSError as e:
        raise Failure(f"cannot run az: {e}")
    if p.returncode != 0:
        msg = (p.stderr or p.stdout).strip() or f"exit code {p.returncode}"
        raise Failure(f"az {' '.join(args[:2])} failed: {msg}")
    try:
        return json.loads(p.stdout)
    except json.JSONDecodeError:
        raise Failure("az returned invalid JSON")


def fetch_workitem(org_url, wid):
    return run_az(["boards", "work-item", "show", "--id", str(wid),
                   "--org", org_url, "--expand", "all"])


def fetch_comments(org_url, project, wid):
    comments, token = [], None
    for _ in range(100):
        args = ["devops", "invoke", "--area", "wit", "--resource", "comments",
                "--route-parameters", f"project={project}", f"workItemId={wid}",
                "--api-version", "7.1-preview", "--org", org_url,
                "--query-parameters", "order=asc", "$top=200"]
        if token:
            args.append(f"continuationToken={token}")
        data = run_az(args)
        comments.extend(data.get("comments", []))
        token = data.get("continuationToken")
        if not token:
            break
    return comments


class MdConverter(HTMLParser):
    """Small HTML to Markdown converter for Azure DevOps rich text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.lists = []  # stack of ["ul"|"ol", counter]
        self.href = []
        self.pre = 0

    def w(self, s):
        self.out.append(s)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("p", "div", "br") and tag != "br":
            self.w("\n\n")
        elif tag == "br":
            self.w("  \n")
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.w("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in ("b", "strong"):
            self.w("**")
        elif tag in ("i", "em"):
            self.w("*")
        elif tag == "code" and not self.pre:
            self.w("`")
        elif tag == "pre":
            self.pre += 1
            self.w("\n\n```\n")
        elif tag in ("ul", "ol"):
            self.lists.append([tag, 0])
            self.w("\n")
        elif tag == "li":
            depth = max(len(self.lists) - 1, 0)
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                mark = f"{self.lists[-1][1]}."
            else:
                mark = "-"
            self.w("\n" + "  " * depth + mark + " ")
        elif tag == "a":
            self.href.append(a.get("href") or "")
            self.w("[")
        elif tag == "img":
            self.w(f"![{a.get('alt') or ''}]({a.get('src') or ''})")
        elif tag == "blockquote":
            self.w("\n\n> ")
        elif tag == "hr":
            self.w("\n\n---\n\n")
        elif tag == "tr":
            self.w("\n")
        elif tag in ("td", "th"):
            self.w(" | ")

    def handle_endtag(self, tag):
        if tag in ("p", "div"):
            self.w("\n\n")
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.w("\n\n")
        elif tag in ("b", "strong"):
            self.w("**")
        elif tag in ("i", "em"):
            self.w("*")
        elif tag == "code" and not self.pre:
            self.w("`")
        elif tag == "pre":
            self.pre = max(self.pre - 1, 0)
            self.w("\n```\n\n")
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self.w("\n")
        elif tag == "a":
            href = self.href.pop() if self.href else ""
            self.w(f"]({href})" if href else "]")

    def handle_data(self, data):
        if self.pre:
            self.w(data)
        else:
            self.w(re.sub(r"\s+", " ", data))


def html_to_md(src):
    if not src:
        return ""
    # Comments may be plain text; only convert when tags or entities exist.
    if not re.search(r"<[a-zA-Z/!]|&[#\w]+;", src):
        return src.strip()
    p = MdConverter()
    try:
        p.feed(src)
        p.close()
        text = "".join(p.out)
    except Exception:
        text = html.unescape(re.sub(r"<[^>]+>", " ", src))
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def ident(v):
    if isinstance(v, dict):
        name = v.get("displayName") or v.get("uniqueName") or ""
        mail = v.get("uniqueName")
        return f"{name} <{mail}>" if mail and mail != name else name
    return str(v) if v else ""


def render(item, comments, comments_error, url):
    f = item.get("fields", {})
    wid = item.get("id")
    out = [f"# {f.get('System.WorkItemType', 'Work item')} {wid}: "
           f"{f.get('System.Title', '')}", "", f"Source: {url}", ""]

    out += ["## Fields", ""]
    shown = set()
    main = [
        ("Type", "System.WorkItemType"), ("State", "System.State"),
        ("Reason", "System.Reason"), ("Assigned to", "System.AssignedTo"),
        ("Created by", "System.CreatedBy"), ("Created", "System.CreatedDate"),
        ("Changed by", "System.ChangedBy"), ("Changed", "System.ChangedDate"),
        ("Project", "System.TeamProject"), ("Area", "System.AreaPath"),
        ("Iteration", "System.IterationPath"), ("Tags", "System.Tags"),
        ("Priority", "Microsoft.VSTS.Common.Priority"),
        ("Severity", "Microsoft.VSTS.Common.Severity"),
    ]
    for label, key in main:
        shown.add(key)
        v = f.get(key)
        if v not in (None, ""):
            out.append(f"- **{label}:** {ident(v)}")

    rich = [
        ("Description", "System.Description"),
        ("Acceptance criteria", "Microsoft.VSTS.Common.AcceptanceCriteria"),
        ("Repro steps", "Microsoft.VSTS.TCM.ReproSteps"),
        ("System info", "Microsoft.VSTS.TCM.SystemInfo"),
    ]
    shown.update(k for _, k in rich)
    shown.update(["System.Title", "System.Id", "System.Rev", "System.CommentCount",
                  "System.AuthorizedAs", "System.AuthorizedDate",
                  "System.PersonId", "System.Watermark",
                  "System.BoardColumn", "System.BoardColumnDone"])

    others = [(k, v) for k, v in f.items()
              if k not in shown and v not in (None, "")]
    for k, v in sorted(others):
        s = ident(v) if isinstance(v, dict) else str(v)
        if re.search(r"<[a-zA-Z/]", s):
            s = html_to_md(s)
        s = s.replace("\n", " ")
        out.append(f"- **{k}:** {s}")
    out.append("")

    for label, key in rich:
        body = html_to_md(f.get(key, ""))
        if body:
            out += [f"## {label}", "", body, ""]

    out += ["## Relations", ""]
    rels = item.get("relations") or []
    if not rels:
        out.append("None.")
    for r in rels:
        attrs = r.get("attributes", {})
        name = attrs.get("name") or ""
        comment = attrs.get("comment")
        target = r.get("url", "")
        m = re.search(r"/workItems/(\d+)$", target, re.I)
        if m:
            target = f"work item {m.group(1)}"
        line = f"- **{r.get('rel', '')}** ({name}): {target}" if name \
            else f"- **{r.get('rel', '')}**: {target}"
        if comment:
            line += f" - {comment}"
        out.append(line)
    out.append("")

    out += ["## Comments", ""]
    if comments_error:
        out.append(f"Comments unavailable: {comments_error}")
    elif not comments:
        out.append("None.")
    for c in comments or []:
        who = ident(c.get("createdBy"))
        when = c.get("createdDate", "")
        out += [f"### {who} - {when}", "", html_to_md(c.get("text", "")), ""]
    return "\n".join(out).rstrip() + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("url")
    ns = ap.parse_args()
    try:
        org_url, project, wid = parse_url(ns.url)
        item = fetch_workitem(org_url, wid)
        try:
            comments, cerr = fetch_comments(org_url, project, wid), None
        except Failure as e:
            comments, cerr = None, str(e)
        sys.stdout.write(render(item, comments, cerr, ns.url))
    except Failure as e:
        print(f"error: {e}")
        return 1
    except Exception as e:  # never crash with a traceback
        print(f"error: unexpected failure: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
