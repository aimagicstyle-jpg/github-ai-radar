"""Chunked GitHub GraphQL queries for metadata enrichment, watchlist, and full repo details."""

from __future__ import annotations

import logging
from typing import Any

import requests

from src.filters.sanitizer import sanitize_issue_body, sanitize_readme
from src.models import CandidateDTO, IssueInfo, ReleaseInfo, RepoDetails

logger = logging.getLogger(__name__)


def _post_graphql(query: str, github_token: str, timeout: int = 30) -> dict[str, Any]:
    resp = requests.post(
        "https://api.github.com/graphql",
        headers={
            "Authorization": f"Bearer {github_token}",
            "Content-Type": "application/json",
        },
        json={"query": query},
        timeout=timeout,
    )
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("errors"):
        logger.warning("GitHub GraphQL returned partial errors: %s", str(payload["errors"])[:300])
    return payload.get("data") or {}


def build_metadata_graphql_query(full_names: list[str]) -> str:
    blocks = []
    for idx, full_name in enumerate(full_names):
        owner, name = full_name.split("/", 1)
        owner_esc = owner.replace('"', "")
        name_esc = name.replace('"', "")
        blocks.append(
            f'''
            repo{idx}: repository(owner: "{owner_esc}", name: "{name_esc}") {{
              nameWithOwner
              description
              stargazerCount
              forkCount
              isArchived
              isFork
              createdAt
              pushedAt
              primaryLanguage {{ name }}
              licenseInfo {{ spdxId }}
              issues(states: OPEN) {{ totalCount }}
              repositoryTopics(first: 8) {{ nodes {{ topic {{ name }} }} }}
              latestRelease {{ tagName publishedAt }}
            }}
            '''
        )
    return "query {\n" + "\n".join(blocks) + "\n}"


def enrich_candidates_metadata(
    candidates: list[CandidateDTO],
    github_token: str,
    chunk_size: int = 10,
    timeout: int = 25,
) -> list[CandidateDTO]:
    """Enriches Trending / Show HN / Watchlist candidates in safe chunks of 10."""
    if not candidates or not github_token:
        return candidates

    enriched: list[CandidateDTO] = []
    for start in range(0, len(candidates), chunk_size):
        chunk = candidates[start : start + chunk_size]
        try:
            data = _post_graphql(
                build_metadata_graphql_query([c.full_name for c in chunk]),
                github_token=github_token,
                timeout=timeout,
            )
        except Exception as exc:
            logger.warning("Metadata enrichment chunk failed (%s); keeping raw data", exc)
            enriched.extend(chunk)
            continue

        for idx, c in enumerate(chunk):
            node = data.get(f"repo{idx}")
            if not node:
                enriched.append(c)
                continue
            topics = [
                n["topic"]["name"]
                for n in ((node.get("repositoryTopics") or {}).get("nodes") or [])
                if n and n.get("topic")
            ]
            rel = node.get("latestRelease") or {}
            enriched.append(
                c.model_copy(
                    update={
                        "full_name": node.get("nameWithOwner") or c.full_name,
                        "description": node.get("description") or c.description,
                        "language": (node.get("primaryLanguage") or {}).get("name") or c.language,
                        "license_spdx": (node.get("licenseInfo") or {}).get("spdxId") or c.license_spdx,
                        "stars": node.get("stargazerCount", c.stars),
                        "forks": node.get("forkCount", c.forks),
                        "open_issues": (node.get("issues") or {}).get("totalCount", c.open_issues),
                        "is_archived": bool(node.get("isArchived", c.is_archived)),
                        "is_fork": bool(node.get("isFork", c.is_fork)),
                        "created_at": (node.get("createdAt") or c.created_at)[:10],
                        "pushed_at": (node.get("pushedAt") or c.pushed_at)[:10],
                        "topics": topics or c.topics,
                        "latest_release": rel.get("tagName") or c.latest_release,
                        "latest_release_date": (rel.get("publishedAt") or c.latest_release_date)[:10],
                    }
                )
            )
    return enriched


def build_batch_graphql_query(full_names: list[str]) -> str:
    blocks = []
    for idx, full_name in enumerate(full_names):
        owner, name = full_name.split("/", 1)
        owner_esc = owner.replace('"', "")
        name_esc = name.replace('"', "")
        blocks.append(
            f'''
            repo{idx}: repository(owner: "{owner_esc}", name: "{name_esc}") {{
              nameWithOwner
              url
              description
              stargazerCount
              forkCount
              isArchived
              isFork
              createdAt
              pushedAt
              primaryLanguage {{ name }}
              licenseInfo {{ spdxId }}
              repositoryTopics(first: 10) {{ nodes {{ topic {{ name }} }} }}
              readmeUpper: object(expression: "HEAD:README.md") {{ ... on Blob {{ text }} }}
              readmeLower: object(expression: "HEAD:readme.md") {{ ... on Blob {{ text }} }}
              readmeCaps: object(expression: "HEAD:README.MD") {{ ... on Blob {{ text }} }}
              readmeRst: object(expression: "HEAD:README.rst") {{ ... on Blob {{ text }} }}
              releases(first: 5, orderBy: {{field: CREATED_AT, direction: DESC}}) {{
                nodes {{ tagName name publishedAt url description }}
              }}
              issues(first: 10, states: OPEN, orderBy: {{field: COMMENTS, direction: DESC}}) {{
                totalCount
                nodes {{ title url comments {{ totalCount }} bodyText }}
              }}
            }}
            '''
        )
    return "query {\n" + "\n".join(blocks) + "\n}"


def _parse_repo_node(base: CandidateDTO, node: dict[str, Any] | None) -> RepoDetails:
    if not node:
        return RepoDetails(candidate=base)

    releases_nodes = (node.get("releases") or {}).get("nodes") or []
    releases = [
        ReleaseInfo(
            tag_name=r.get("tagName") or "",
            name=r.get("name") or "",
            published_at=(r.get("publishedAt") or "")[:10],
            url=r.get("url") or "",
            description=(r.get("description") or "")[:400],
        )
        for r in releases_nodes
        if r
    ]

    issues_nodes = (node.get("issues") or {}).get("nodes") or []
    issues = [
        IssueInfo(
            title=i.get("title") or "",
            url=i.get("url") or "",
            comments_count=(i.get("comments") or {}).get("totalCount", 0),
            body_snippet=sanitize_issue_body(i.get("bodyText") or ""),
        )
        for i in issues_nodes
        if i
    ]

    raw_readme = (
        (node.get("readmeUpper") or {}).get("text")
        or (node.get("readmeLower") or {}).get("text")
        or (node.get("readmeCaps") or {}).get("text")
        or (node.get("readmeRst") or {}).get("text")
        or ""
    )
    topics = [
        n["topic"]["name"]
        for n in ((node.get("repositoryTopics") or {}).get("nodes") or [])
        if n and n.get("topic")
    ]

    enriched = base.model_copy(
        update={
            "full_name": node.get("nameWithOwner") or base.full_name,
            "description": node.get("description") or base.description,
            "language": (node.get("primaryLanguage") or {}).get("name") or base.language,
            "license_spdx": (node.get("licenseInfo") or {}).get("spdxId") or base.license_spdx,
            "stars": node.get("stargazerCount", base.stars),
            "forks": node.get("forkCount", base.forks),
            "open_issues": (node.get("issues") or {}).get("totalCount", base.open_issues),
            "is_archived": bool(node.get("isArchived", base.is_archived)),
            "is_fork": bool(node.get("isFork", base.is_fork)),
            "created_at": (node.get("createdAt") or base.created_at)[:10],
            "pushed_at": (node.get("pushedAt") or base.pushed_at)[:10],
            "topics": topics or base.topics,
            "latest_release": base.latest_release or (releases[0].tag_name if releases else ""),
            "latest_release_date": base.latest_release_date or (releases[0].published_at if releases else ""),
        }
    )

    return RepoDetails(
        candidate=enriched,
        readme_text=sanitize_readme(raw_readme),
        releases=releases,
        issues=issues,
    )


def fetch_details_batch(
    candidates: list[CandidateDTO],
    github_token: str,
    chunk_size: int = 5,
    timeout: int = 30,
) -> dict[str, RepoDetails]:
    if not candidates:
        return {}

    if not github_token:
        logger.warning("GITHUB_TOKEN is empty — using minimal candidate metadata without GraphQL")
        return {c.full_name.lower(): RepoDetails(candidate=c) for c in candidates}

    results: dict[str, RepoDetails] = {}
    for start in range(0, len(candidates), chunk_size):
        chunk = candidates[start : start + chunk_size]
        try:
            data = _post_graphql(
                build_batch_graphql_query([c.full_name for c in chunk]),
                github_token=github_token,
                timeout=timeout,
            )
            for idx, c in enumerate(chunk):
                results[c.full_name.lower()] = _parse_repo_node(c, data.get(f"repo{idx}"))
        except Exception as exc:
            logger.warning("GraphQL chunk failed (%s); falling back to per-repo fetch", exc)
            for c in chunk:
                try:
                    data = _post_graphql(
                        build_batch_graphql_query([c.full_name]),
                        github_token=github_token,
                        timeout=timeout,
                    )
                    results[c.full_name.lower()] = _parse_repo_node(c, data.get("repo0"))
                except Exception as inner_exc:
                    logger.warning("Single GraphQL fetch failed for %s: %s", c.full_name, inner_exc)
                    results[c.full_name.lower()] = RepoDetails(candidate=c)

    return results
