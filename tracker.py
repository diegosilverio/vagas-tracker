#!/usr/bin/env python3
"""Rastreador diário de vagas: lê os sistemas de vagas (ATS) das empresas em
companies.yml, filtra pelas regras de config.yml e lista só as vagas novas."""
import argparse, datetime as dt, html, json, re, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

ROOT = Path(__file__).parent
SEEN_FILE = ROOT / "data" / "seen.json"
UA = {"User-Agent": "Mozilla/5.0 (vagas-tracker)", "Accept": "application/json"}


def fetch(url, as_json=True, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read().decode("utf-8", "ignore")
            return json.loads(body) if as_json else body
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and i < tries - 1:
                time.sleep(5 * (i + 1))
                continue
            raise
        except Exception:
            if i < tries - 1:
                time.sleep(3)
                continue
            raise


def job(company, jid, title, url, location="", remote=False, published=""):
    return {"key": f"{company}::{jid}", "company": company, "title": (title or "").strip(),
            "url": url, "location": (location or "").strip(), "remote": bool(remote),
            "published": published or ""}


# ---- um leitor por sistema de vagas ---------------------------------------
def greenhouse(c, slug):
    d = fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
    return [job(c, j["id"], j["title"], j["absolute_url"], (j.get("location") or {}).get("name", ""),
                published=j.get("first_published") or j.get("updated_at", "")) for j in d.get("jobs", [])]


def lever(c, slug):
    d = fetch(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    out = []
    for j in d:
        cat = j.get("categories") or {}
        loc = ", ".join(cat.get("allLocations") or [cat.get("location", "")])
        ts = j.get("createdAt")
        pub = dt.datetime.fromtimestamp(ts / 1000, dt.timezone.utc).isoformat() if ts else ""
        out.append(job(c, j["id"], j.get("text"), j.get("hostedUrl"), loc,
                       j.get("workplaceType") == "remote", pub))
    return out


def ashby(c, slug):
    d = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
    out = []
    for j in d.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location", "")] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        out.append(job(c, j["id"], j.get("title"), j.get("jobUrl"), ", ".join(l for l in locs if l),
                       j.get("isRemote") or j.get("workplaceType") == "Remote", j.get("publishedAt", "")))
    return out


def workable(c, slug):
    d = fetch(f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
    out = []
    for j in d.get("jobs", []):
        loc = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        out.append(job(c, j.get("shortcode") or j.get("id"), j.get("title"),
                       j.get("url") or j.get("shortlink") or f"https://apply.workable.com/{slug}/j/{j.get('shortcode')}/",
                       loc, j.get("telecommuting"), j.get("published_on", "")))
    return out


def gupy(c, slug):
    body = fetch(f"https://{slug}.gupy.io/", as_json=False)
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', body, re.S)
    jobs = json.loads(m.group(1))["props"]["pageProps"].get("jobs") or [] if m else []
    out = []
    for j in jobs:
        wp = j.get("workplace") or {}
        a = wp.get("address") or {}
        loc = ", ".join(x for x in (a.get("city"), a.get("stateShortName"), a.get("country")) if x)
        remote = wp.get("workplaceType") == "remote"
        if remote:
            loc = (loc + " (remoto)").strip()
        out.append(job(c, j["id"], j.get("title"), f"https://{slug}.gupy.io/jobs/{j['id']}", loc, remote))
    return out


READERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "workable": workable, "gupy": gupy}


# ---- filtros ----------------------------------------------------------------
def compile_terms(terms):
    return [re.compile(r"(?<![a-z])" + re.escape(t.lower()) + r"(?![a-z])") for t in terms or []]


def matches(j, cfg, company_cfg):
    title = j["title"].lower()
    kw = compile_terms(company_cfg.get("keywords") or cfg["keywords"])
    if not any(p.search(title) for p in kw):
        return False
    if any(p.search(title) for p in compile_terms(cfg.get("exclude_keywords"))):
        return False
    if company_cfg.get("any_location") or not cfg.get("locations"):
        return True
    loc = j["location"].lower()
    if not loc:
        return True  # sem local informado: melhor mostrar do que perder
    # 1) cita o Brasil ou a região diretamente -> entra
    if any(p.search(loc) for p in compile_terms(cfg["locations"])):
        return True
    # 2) remoto "genérico" (Remote, Anywhere, Worldwide) sem restrição de país -> entra
    generic = any(p.search(loc) for p in compile_terms(cfg.get("remote_terms")))
    blocked = any(p.search(loc) for p in compile_terms(cfg.get("exclude_locations")))
    return generic and not blocked


# ---- execução ---------------------------------------------------------------
def run(dry=False):
    cfg = yaml.safe_load((ROOT / "config.yml").read_text())
    companies = yaml.safe_load((ROOT / "companies.yml").read_text())["companies"]
    seen = json.loads(SEEN_FILE.read_text()) if SEEN_FILE.exists() else {}
    first_run = not seen
    today = dt.date.today().isoformat()

    def read(c):
        try:
            return c, READERS[c["ats"]](c["name"], c["slug"]), None
        except Exception as e:
            return c, [], f"{type(e).__name__}: {e}"

    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(read, companies))

    new, current, errors, total = [], set(), [], 0
    for c, jobs, err in results:
        if err:
            errors.append(f"{c['name']} ({c['ats']}/{c['slug']}): {err}")
            continue
        total += len(jobs)
        for j in jobs:
            if not matches(j, cfg, c):
                continue
            current.add(j["key"])
            if j["key"] not in seen:
                new.append(j)

    for k in current:
        seen.setdefault(k, {"first_seen": today})
        seen[k]["last_seen"] = today
    cutoff = (dt.date.today() - dt.timedelta(days=60)).isoformat()
    seen = {k: v for k, v in seen.items() if v.get("last_seen", today) >= cutoff}

    new.sort(key=lambda j: (j["company"].lower(), j["title"].lower()))
    report = build_report(new, errors, len(companies), total, len(current), first_run)
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data" / "report.md").write_text(report)
    (ROOT / "data" / "new_count.txt").write_text(str(len(new)))
    if not dry:
        SEEN_FILE.write_text(json.dumps(seen, indent=1, sort_keys=True, ensure_ascii=False))
    print(report)
    return len(new)


def build_report(new, errors, n_companies, total, n_match, first_run):
    lines = []
    if first_run:
        lines.append("**Primeira execução:** abaixo estão todas as vagas que já estão abertas e passam nos seus filtros. "
                     "Daqui pra frente, só aparecem as novas.\n")
    if new:
        lines.append(f"### {len(new)} vaga(s) nova(s)\n")
        cur = None
        for j in new:
            if j["company"] != cur:
                cur = j["company"]
                lines.append(f"\n**{cur}**\n")
            extra = f" · {j['location']}" if j["location"] else ""
            lines.append(f"- [{html.unescape(j['title'])}]({j['url']}){extra}")
    else:
        lines.append("Nenhuma vaga nova hoje.")
    lines.append(f"\n---\n{n_companies} empresas verificadas · {total} vagas abertas no total · "
                 f"{n_match} passam nos seus filtros.")
    if errors:
        lines.append("\n**Não consegui ler:**\n" + "\n".join(f"- {e}" for e in errors))
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="não salva o histórico de vagas vistas")
    run(ap.parse_args().dry_run)
