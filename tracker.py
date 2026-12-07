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
                wait = e.headers.get("Retry-After") if e.code == 429 else None
                time.sleep(min(int(wait), 90) if wait and wait.isdigit() else 15 * (i + 1))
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


# ---- leitores específicos (páginas próprias) --------------------------------
def deel(c, slug="deel"):
    """deel.com/careers embute as vagas (vindas do Ashby) no HTML da página."""
    body = fetch("https://www.deel.com/careers/", as_json=False).replace('\\"', '"')
    dec, out, seen = json.JSONDecoder(), [], set()
    for m in re.finditer(r'\{"ashby_id":', body):
        try:
            j, _ = dec.raw_decode(body, m.start())
        except ValueError:
            continue
        if j.get("is_listed") is False or j["ashby_id"] in seen:
            continue
        seen.add(j["ashby_id"])
        loc = ", ".join(j.get("all_locations") or [j.get("location_name") or ""])
        url = (j.get("external_link") or "").replace("/application", "") or \
            f"https://www.deel.com/careers/position/?ashby_jid={j['ashby_id']}"
        out.append(job(c, j["ashby_id"], j.get("title"), url, loc, published=j.get("ashby_published_date", "")))
    if not out:
        raise RuntimeError("nenhuma vaga encontrada na página (o formato pode ter mudado)")
    return out


def nodi(c, slug):
    """Página de vagas da Nodi (ex.: app.nodi.global/company/dlocal)."""
    d = fetch(f"https://api.nodi.global/job-offers/active/company/{slug}")
    return [job(c, j["id"], j.get("title"), j.get("magic_link") or f"https://app.nodi.global/jobs/public/{j['id']}",
                j.get("location", ""), (j.get("modality") or "").lower() == "remote", j.get("created_at", ""))
            for j in d if j.get("posting_visibility", "public") == "public"]


def bamboohr(c, slug):
    d = fetch(f"https://{slug}.bamboohr.com/careers/list")
    out = []
    for j in d.get("result", []):
        l, a = j.get("location") or {}, j.get("atsLocation") or {}
        loc = ", ".join(x for x in (l.get("city"), l.get("state"), a.get("country")) if x)
        out.append(job(c, j["id"], j.get("jobOpeningName"), f"https://{slug}.bamboohr.com/careers/{j['id']}",
                       loc, bool(j.get("isRemote"))))
    return out


def rappi(c, slug="rappi"):
    body = fetch("https://careers.rappi.com/en/careers", as_json=False)
    items = re.findall(r'href="(/en/careers/[0-9a-f-]{36})"><div[^>]*><span[^>]*>([^<]+)</span>'
                       r'<span[^>]*>([^<]*)</span>', body)
    if not items:
        raise RuntimeError("nenhuma vaga encontrada na página (o formato pode ter mudado)")
    return [job(c, href.rsplit("/", 1)[1], html.unescape(html.unescape(t)), "https://careers.rappi.com" + href,
                html.unescape(l).replace(" • ", ", ")) for href, t, l in items]


def globant(c, slug="globant"):
    out, page, pages = [], 1, 1
    while page <= pages and page <= 40:
        req = urllib.request.Request("https://career.globant.com/api/sap/job-requisition-v1",
                                     data=json.dumps({"page": page, "q": "", "country": "", "deparment": ""}).encode(),
                                     headers={**UA, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=40) as r:
            d = json.loads(r.read())
        pages = d.get("totalPages") or 1
        for j in d.get("jobRequisition", []):
            out.append(job(c, j["jobReqId"], j.get("jobTitle"), f"https://career.globant.com/?id={j['jobReqId']}",
                           j.get("location") or j.get("country", ""), published=j.get("createdDateTime", "")))
        page += 1
    return out


def automattic(c, slug="automattic"):
    """A página embute as vagas (vindas do Greenhouse) num JSON dentro do HTML."""
    body = fetch("https://automattic.com/work-with-us/jobs/", as_json=False)
    items = re.findall(r'"id":(\d+),"internal_job_id":\d+,"title":"((?:[^"\\]|\\.)*)","slug":"([^"]+)"', body)
    if not items:
        raise RuntimeError("nenhuma vaga encontrada na página (o formato pode ter mudado)")
    out, seen = [], set()
    for jid, t, sl in items:
        if jid in seen:
            continue
        seen.add(jid)
        title = html.unescape(json.loads(f'"{t}"'))
        out.append(job(c, jid, title, f"https://automattic.com/work-with-us/job/{sl}/", "Remote"))
    return out


def hotmart(c, slug="hotmart"):
    body = fetch("https://hotmart.com/en/jobs/positions", as_json=False)
    items = re.findall(r'data-event-label="([^"]+)"[^>]*href="(/en/jobs/positions/(\d+))"', body)
    if not items:
        raise RuntimeError("nenhuma vaga encontrada na página (o formato pode ter mudado)")
    out, seen = [], set()
    for t, href, jid in items:
        if jid not in seen:
            seen.add(jid)
            out.append(job(c, jid, html.unescape(t), "https://hotmart.com" + href))
    return out


def tractian(c, slug="tractian"):
    body = fetch("https://careers.tractian.com/jobs", as_json=False)
    items = re.findall(r'data-ph-capture-attribute-job_id="([^"]+)" data-ph-capture-attribute-job_title="([^"]*)"'
                       r'[^>]*?data-ph-capture-attribute-location="([^"]*)" data-ph-capture-attribute-work_type="([^"]*)"',
                       body)
    if not items:
        raise RuntimeError("nenhuma vaga encontrada na página (o formato pode ter mudado)")
    out, seen = [], set()
    for jid, t, loc, wt in items:
        if jid not in seen:
            seen.add(jid)
            loc = html.unescape(loc) + (" (remote)" if wt == "remote" else "")
            out.append(job(c, jid, html.unescape(t), f"https://careers.tractian.com/jobs/{jid}", loc, wt == "remote"))
    return out


def shopify(c, slug="shopify"):
    body = fetch("https://www.shopify.com/careers", as_json=False).replace('\\"', '"')
    dec, out = json.JSONDecoder(), {}
    for m in re.finditer(r'\{"id":"[0-9a-f-]{36}","title":', body):
        try:
            j, _ = dec.raw_decode(body, m.start())
        except ValueError:
            continue
        if j.get("href"):
            out[j["id"]] = job(c, j["id"], j.get("title"), "https://www.shopify.com" + j["href"],
                               ", ".join(j.get("locations") or [j.get("location") or ""]))
    if not out:
        raise RuntimeError("nenhuma vaga encontrada na página (o formato pode ter mudado)")
    return list(out.values())


def inhire(c, slug):
    req = urllib.request.Request("https://api.inhire.app/job-posts/public/pages", headers={**UA, "X-Tenant": slug})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read())
    return [job(c, j["jobId"], j.get("displayName"), f"https://{slug}.inhire.app/vagas/{j['jobId']}",
                (j.get("location") or "") + (" (remoto)" if (j.get("workplaceType") or "").lower() == "remote" else ""),
                (j.get("workplaceType") or "").lower() == "remote")
            for j in d.get("jobsPage", []) if j.get("status", "published") == "published"]


def cloudwalk(c, slug="cloudwalk"):
    body = fetch("https://lp.cloudwalk.io/jobs", as_json=False)
    items = re.findall(r'href="/jobs/([A-Za-z0-9_-]+)"><div[^>]*><p class="[^"]*cardTitle[^"]*">([^<]+)</p>'
                       r'<div>(?:<p class="[^"]*cardMeta[^"]*">([^<]*)</p>)?', body)
    if not items:
        raise RuntimeError("nenhuma vaga encontrada na página (o formato pode ter mudado)")
    out = []
    for sl, t, meta in items:
        loc = html.unescape(meta or "").split(" · ")[0] if " · " in (meta or "") else ""
        out.append(job(c, sl[-22:], html.unescape(t), f"https://lp.cloudwalk.io/jobs/{sl}", loc))
    return out


def fullstack(c, slug="fullstack"):
    """talent.fullstack.com: a mesma vaga aparece uma vez por cidade; aqui vira uma só."""
    base = "https://api-v1.fullstack.com/api/job-postings/public?take=30&page="
    first = fetch(base + "1")
    pages = first.get("meta", {}).get("pageCount", 1)
    with ThreadPoolExecutor(4) as ex:
        rest = list(ex.map(lambda n: fetch(base + str(n)), range(2, min(pages, 200) + 1)))
    grouped = {}
    for d in [first] + rest:
        for j in d.get("data", []):
            if not j.get("isPublished", True):
                continue
            g = grouped.setdefault(j.get("jobId") or j["id"], {"title": j.get("jobTitle"), "id": j["id"], "locs": []})
            for l in (j.get("regionGroup"), j.get("region")):
                if l and l not in g["locs"]:
                    g["locs"].append(l)
    return [job(c, jid, g["title"], f"https://talent.fullstack.com/jobs/{g['id']}", ", ".join(g["locs"]))
            for jid, g in grouped.items()]


READERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "workable": workable, "gupy": gupy,
           "deel": deel, "nodi": nodi, "bamboohr": bamboohr, "rappi": rappi, "globant": globant,
           "automattic": automattic, "hotmart": hotmart, "tractian": tractian,
           "shopify": shopify, "inhire": inhire,
           "cloudwalk": cloudwalk, "fullstack": fullstack}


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
