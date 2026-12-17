#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gera a dashboard estatica (index.html) do funil de vendas "Ferias Sem Caverna"
a partir de 2 abas da planilha "Dashboard | Ferias sem caverna":

  - "Leads" (gid 0): dados do Meta Ads puxados pelo Adveronix (nivel anuncio,
    quebra diaria): gasto, impressoes, cliques, LP views, checkouts e LEADS.
    Os leads do dashboard vem da coluna "Leads" desta aba (nao ha lista de
    pessoas neste funil) — cada lead vira 1 registro em leads[].
  - "Compradores" (gid 649461939): 1 linha por venda (webhook do checkout).
    Atribuicao por UTM: utm_campaign -> campanha, utm_medium -> conjunto,
    utm_content -> anuncio (mesmos nomes do Meta via {{campaign.name}} etc.).
    So entram vendas com Status aprovado (ou Status vazio).

Neste funil nao ha criterio de MQL: as metricas de MQL ficam em "-".

Este script apenas LE as planilhas (export CSV publico) e emite os REGISTROS
BRUTOS (leads[], meta[] e sales[]) dentro do HTML. Todos os filtros,
agregacoes, KPIs, tabelas e graficos sao calculados no navegador. Nunca
escreve nada de volta.

Teste local: --meta-file / --sales-file apontando para CSVs baixados.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta

SPREADSHEET_ID = "1oj4VyTlGs0DjwEbRf2AvpiVM2Wk_Tb-lZgHWr1-iR-g"
GID_META = "0"              # aba "Página 1" (Meta Ads via Adveronix)
GID_SALES = "649461939"     # aba "Compradores" (fallback; o build procura a aba pelo NOME)
TAB_SALES = "Compradores"
TAB_LEADS_QUIZ = "Leads Quiz"   # gravada pelo Apps Script do quiz (SETUP-LEADS-QUIZ.md) — fallback
# Planilha das respostas do quiz (alimentada pelo banco do site, com UTMs). Fonte
# principal de leads: só entram linhas COM UTM; e-mail repetido conta 1x.
LEADS_SPREADSHEET_ID = "1CDnvc-LURRamd4mpzdyFX4HgnLgIzvSrOZpDTVDI_qo"
TAB_LEADS = "Leads do quiz"
GID_LEADS = "1441923810"    # fallback se a aba não for achada pelo nome
# Eventos do quiz gravados pelo site (1 linha por evento): data | session_id | evento |
# etapa | home_variant | utm_*. Quando a aba existe, ela é a FONTE do funil do quiz
# (pessoas = session_id únicos por etapa); as conversões "FSC | …" do Meta viram fallback.
TAB_EVENTS = "Eventos do quiz"
# E-mails de TESTE: nunca contam como lead (comparação sem caixa/espaços).
EXCLUDED_EMAILS = {"oi.@gmail.com"}

# Etapas do quiz = conversões personalizadas "FSC | <evento>" puxadas pelo Adveronix
# na Página 1 (ordem do funil). Coluna achada pelo final do nome (ex.: "FSC | QuizStep_3").
QUIZ_STEPS = [
    ("QuizStart", "Começou o quiz"),
    ("QuizStep_1", "1 · Seu nome"),
    ("QuizStep_2", "2 · Filho ou filha"),
    ("QuizStep_3", "3 · Nome do filho(a)"),
    ("QuizStep_4", "4 · Idade"),
    ("QuizStep_5", "5 · Plano das férias"),
    ("QuizStep_6", "6 · Como foi o dia (sintoma)"),
    ("QuizStep_7", "7 · Quando conta algo (gatilho)"),
    ("QuizStep_8", "8 · Medo"),
    ("QuizStep_9", "9 · Compromisso"),
    ("QuizComplete", "Terminou o quiz"),
    ("ViewGate", "Viu o pedido de e-mail"),
    ("ViewOffer", "Viu a oferta"),
]
EXPORT_URL = "https://docs.google.com/spreadsheets/d/{sid}/export?format=csv&gid={gid}"

# Identificação do cliente/conta (usada só em textos/relatórios — não afeta o cruzamento de dados).
CLIENT_NAME = "Dashboard de vendas Férias Sem Caverna"
MAIN_PRODUCT = "Férias Sem Caverna"
# Sigla/prefixo comum às campanhas do funil. Vazio = todas as campanhas da conta
# entram no dashboard (nenhum filtro). Preencha quando a sigla for definida.
MAIN_PRODUCT_PREFIX = ""

# Status da aba Compradores que contam como venda (comparação sem acento/caixa,
# por substring). Status vazio também conta.
APPROVED_STATUS = ("aprovad", "approved", "paid", "pago", "complet", "concluid")

BRT = timezone(timedelta(hours=-3))   # horario de Brasilia (exibicao)
TAX_FACTOR = 1.13806   # fator padrão de imposto/taxa sobre o gasto de mídia paga (Meta Ads) = 13,806%.
                       # Default do template para toda nova dash criada a partir dele; ajuste apenas
                       # se o cliente tiver um fator diferente, ou use 1.0 se não houver imposto.

# --------------------------------------------------------------------------- #
# Regras da aba Relatório (Top/Piores anúncios)
# --------------------------------------------------------------------------- #
# Amostra mínima para julgar um anúncio como "vencedor" ou "ruim". Abaixo disso
# ele entra como "Em observação" (dado insuficiente) — nunca é classificado só
# porque teve 1 resultado com pouco investimento. Ajuste conforme o ticket/CAC.
SAMPLE_MIN_SPEND = 100.0   # gasto mínimo (R$) para amostra relevante
SAMPLE_MIN_MQLS = 3        # MQLs mínimos para julgar qualidade profunda
TOP_ADS_N = 10             # nº de linhas em Top / Piores anúncios

# Metas & parâmetros da conta (DEFAULTS do painel editável da aba Relatório).
# São só o valor inicial: o usuário edita no navegador (persistido em
# localStorage) e as tabelas de anúncios recoram CPMQL/CAC e reavaliam a
# amostra ao vivo. None = "meta não definida" (métrica aparece sem cor até o
# gestor preencher).
META_CPMQL = None          # meta de CPMQL (R$/MQL); None = não definida
META_CAC = None            # meta de CAC (R$/venda); None = não definida
VOLUME_MIN_AMOSTRAL = SAMPLE_MIN_MQLS  # conversões (MQLs) mínimas p/ amostra confiável
N_DIAS_CORTE = 5           # dias consecutivos acima do teto p/ considerar corte


# --------------------------------------------------------------------------- #
# Leitura
# --------------------------------------------------------------------------- #
FETCH_RETRIES = 3       # tentativas totais em caso de timeout/erro de rede no export CSV
FETCH_RETRY_DELAY = 15  # segundos entre tentativas (o Google Sheets às vezes trava a resposta)


def fetch_csv(url: str) -> list[list[str]]:
    req = urllib.request.Request(url, headers={"User-Agent": "dash-template-bot/1.0"})
    last_err: Exception | None = None
    for attempt in range(1, FETCH_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            return list(csv.reader(io.StringIO(raw)))
        except urllib.error.HTTPError as exc:
            # 400/404 = aba inexistente (gid apagado/recriado). Não adianta tentar de novo:
            # publica com a aba vazia e avisa no log, em vez de derrubar o dashboard inteiro.
            if exc.code in (400, 404):
                print(f"::warning::[fetch_csv] aba não encontrada (HTTP {exc.code}) em {url} — "
                      f"seguindo com ela VAZIA. Confira o gid em build/build.py.", file=sys.stderr)
                return []
            last_err = exc
            if attempt < FETCH_RETRIES:
                print(f"[fetch_csv] tentativa {attempt}/{FETCH_RETRIES} falhou ({exc!r}); "
                      f"tentando de novo em {FETCH_RETRY_DELAY}s...", file=sys.stderr)
                time.sleep(FETCH_RETRY_DELAY)
        except (TimeoutError, urllib.error.URLError) as exc:
            last_err = exc
            if attempt < FETCH_RETRIES:
                print(f"[fetch_csv] tentativa {attempt}/{FETCH_RETRIES} falhou ({exc!r}); "
                      f"tentando de novo em {FETCH_RETRY_DELAY}s...", file=sys.stderr)
                time.sleep(FETCH_RETRY_DELAY)
    raise last_err


def read_csv_file(path: str) -> list[list[str]]:
    with open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
        return list(csv.reader(f))


def load_rows(url: str, local: str | None) -> list[list[str]]:
    return read_csv_file(local) if local else fetch_csv(url)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def norm(s: str | None) -> str:
    return strip_accents((s or "").strip().lower())


def to_float(v) -> float:
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^\d,.\-]", "", str(v).strip())
    if not s:
        return 0.0
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def parse_date(v: str) -> str | None:
    if not v:
        return None
    s = str(v).strip()
    if not s:
        return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    s = re.split(r"[ T]\d{1,2}:\d{2}", s)[0].strip()   # tira a hora ("01/12/2026 19:46:38")
    for fmt in ("%d/%m/%Y", "%m/%d/%Y", "%d/%m/%y", "%b %d, %Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def is_test_lead(rowtext: str) -> bool:
    return "<test lead" in rowtext.lower()


def is_approved(status: str | None) -> bool:
    """Venda conta se o Status estiver vazio ou indicar aprovação."""
    st = norm(status)
    return not st or any(k in st for k in APPROVED_STATUS)


def campaign_allowed(camp: str) -> bool:
    """Filtro pela sigla do funil (MAIN_PRODUCT_PREFIX). Vazio = tudo entra."""
    return not MAIN_PRODUCT_PREFIX or norm(MAIN_PRODUCT_PREFIX) in norm(camp)


def pretty_specialty(v: str) -> str:
    s = (v or "").strip()
    return s if s else "Sem resposta"


def mask_email(e: str) -> str:
    e = (e or "").strip()
    if "@" not in e:
        return "—"
    user, dom = e.split("@", 1)
    keep = user[:2] if len(user) > 2 else user[:1]
    return f"{keep}****@{dom}"


def mask_phone(p: str) -> str:
    digits = re.sub(r"\D", "", p or "")
    return f"…{digits[-4:]}" if len(digits) >= 4 else "—"


def norm_phone(p: str) -> str:
    return re.sub(r"\D", "", p or "")


def canon_phone(p: str) -> str:
    """Chave CANÔNICA de telefone p/ cruzar Compradores × Conversas, robusta às
    3 variações que faziam o mesmo número não bater quando comparado só por
    dígitos (norm_phone):
      - DDI "55" presente de um lado e ausente do outro
        (5511988887777 vs 11988887777);
      - 9º dígito do celular presente/ausente
        (11988887777 vs 1188887777);
      - máscara/espacos/parênteses (já removidos por norm_phone).
    Estratégia: remove o DDI 55 (quando sobra DDD+número) e usa DDD (2 díg.) +
    ÚLTIMOS 8 DÍGITOS — que é o mesmo com ou sem o 9. Devolve chave de 10 díg.
    (DDD+8). Números curtos/estrangeiros (< 10 díg. após limpar) voltam como
    estão, pra não colidir à toa."""
    d = norm_phone(p)
    if len(d) > 11 and d.startswith("55"):
        d = d[2:]            # tira DDI do Brasil, sobrando DDD + local
    if len(d) >= 10:
        return d[:2] + d[-8:]   # DDD + últimos 8 (drop do 9º dígito, se houver)
    return d


def first_last_initial(name: str) -> str:
    parts = (name or "").strip().split()
    if not parts:
        return "—"
    return parts[0] if len(parts) == 1 else f"{parts[0]} {parts[-1][:1]}."


def valid_utm(campaign: str) -> bool:
    c = norm(campaign)
    return bool(c) and c not in ("-", "—", "nao encontrado")


# --------------------------------------------------------------------------- #
# Indexacao das colunas
# --------------------------------------------------------------------------- #
def header_index(header, wanted, fallback):
    idx = {}
    hn = [norm(h) for h in header]
    for key, aliases in wanted.items():
        found = None
        for a in aliases:
            a = norm(a)
            for i, h in enumerate(hn):
                if h == a or (a and a in h):
                    found = i
                    break
            if found is not None:
                break
        idx[key] = found if found is not None else fallback.get(key)
    return idx


def cell(row, i):
    if i is None or i < 0 or i >= len(row):
        return ""
    return (row[i] or "").strip()


# --------------------------------------------------------------------------- #
# Compradores -> vendas atribuidas por UTM
# --------------------------------------------------------------------------- #
def build_sales(sales_rows):
    """1 registro por linha APROVADA da aba Compradores, na data real da compra.
    camp/adset/ad vem das UTMs (utm_campaign/utm_medium/utm_content). Sem
    utm_campaign valida, a venda conta nos totais como "(sem campanha)"/org."""
    header = sales_rows[0] if sales_rows else []
    idx = header_index(
        header,
        {"date": ["data"], "status": ["status"], "faturamento": ["faturamento"], "receita": ["receita"],
         "campaign": ["utm_campaign"], "adset": ["utm_medium"], "ad": ["utm_content"]},
        {},
    )
    sales, skipped = [], 0
    for row in sales_rows[1:]:
        if not any((c or "").strip() for c in row):
            continue
        if not is_approved(cell(row, idx["status"])):
            skipped += 1
            continue
        camp_raw = cell(row, idx["campaign"])
        ok = valid_utm(camp_raw)
        sales.append({
            "d": parse_date(cell(row, idx["date"])),
            "src": "meta" if ok else "org",
            "camp": camp_raw if ok else "(sem campanha)",
            "adset": (cell(row, idx["adset"]) or "(sem conjunto)") if ok else "(sem conjunto)",
            "ad": (cell(row, idx["ad"]) or "(sem anúncio)") if ok else "(sem anúncio)",
            "vendas": 1,
            "fat": round(to_float(cell(row, idx["faturamento"])), 2),
            "receita": round(to_float(cell(row, idx["receita"])), 2),
        })
    sem = sum(1 for x in sales if x["src"] == "org")
    print(f"  compradores: {len(sales)} venda(s) aprovada(s), {sem} sem UTM de campanha, "
          f"{skipped} ignorada(s) por status", file=sys.stderr)
    return sales


# --------------------------------------------------------------------------- #
# Processamento -> registros brutos
# --------------------------------------------------------------------------- #
def name_key(s):
    """Chave de agrupamento de nomes de campanha/conjunto/anúncio: ignora caixa,
    acentos, espaços extras/invisíveis e a diferença entre `_`, `-` e espaço —
    o mesmo anúncio chega da Conversas e do Meta Ads com grafias levemente
    diferentes e, sem isso, vira linhas duplicadas na dash."""
    t = unicodedata.normalize("NFKD", str(s or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[​-‍﻿]", "", t).casefold()
    return re.sub(r"[\s_\-]+", " ", t).strip()


def unify_names(meta, leads, sales, ad_links):
    """Troca camp/adset/ad por um nome canônico por name_key (preferindo a grafia
    do Meta Ads, que é a do gerenciador) em leads[]/meta[]/sales[]/ad_links."""
    for field in ("camp", "adset", "ad"):
        canon = {}
        for rec in meta + leads + sales:  # meta primeiro => grafia do Meta vence
            v = rec.get(field)
            if v:
                canon.setdefault(name_key(v), re.sub(r"\s+", " ", v).strip())
        for rec in meta + leads + sales:
            v = rec.get(field)
            if v:
                rec[field] = canon[name_key(v)]
        if field == "ad":
            fixed = {}
            for k, link in ad_links.items():
                fixed.setdefault(canon.get(name_key(k), k), link)
            ad_links.clear()
            ad_links.update(fixed)


def meta_id(v) -> str:
    """ID do Meta só com dígitos (Adveronix às vezes formata como número)."""
    return re.sub(r"\D", "", str(v or "").split(".")[0].split(",")[0])


def utm_attrib(utms, id_names):
    """Atribuição por UTM (leads e eventos do quiz). utms = dict source/medium/
    campaign/content/term (já limpos). Devolve dict src/plat/camp/adset/ad + se é
    pago sem campanha identificada (para o ::warning::)."""
    src_raw = norm(utms["source"])
    med_raw = norm(utms["medium"])
    paid = any(k in src_raw for k in ("meta", "facebook", "fb", "instagram_ads", "ads")) or (
        bool(utms["campaign"]) and not src_raw)
    # IDs do Meta vindos da UTM
    parts = [meta_id(x) for x in utms["content"].split("--")] if "--" in utms["content"] else []
    cid = parts[0] if len(parts) >= 1 else ""
    sid = (parts[1] if len(parts) >= 2 else "") or meta_id(utms["term"])
    aid = parts[2] if len(parts) >= 3 else ""
    camp = id_names.get(("camp", cid)) if cid else None
    adset = id_names.get(("adset", sid)) if sid else None
    ad = id_names.get(("ad", aid)) if aid else None
    if paid and not parts and utms["campaign"]:   # UTM com nomes (formato antigo)
        camp, adset, ad = utms["campaign"], utms["medium"] or None, utms["content"] or None
    return {
        "src": "meta" if paid else "org",
        "plat": ("ig" if ("insta" in med_raw or "ig" in src_raw or "insta" in src_raw) else "fb") if paid else "—",
        "camp": camp or "(sem campanha)",
        "adset": adset or "(sem conjunto)",
        "ad": ad or "(sem anúncio)",
        "sem_id": bool(paid and not camp),
    }


UTM_ALIASES = {"source": ["utm_source"], "medium": ["utm_medium"], "campaign": ["utm_campaign"],
               "content": ["utm_content"], "term": ["utm_term"]}


def row_utms(row, idx):
    utms = {k: cell(row, idx[k]) for k in UTM_ALIASES}
    return {k: ("" if not valid_utm(v) else v) for k, v in utms.items()}


def build_quiz_leads(rows, id_names=None, only_utm=False):
    """Leads do quiz: 1 linha = 1 lead. Aceita a planilha "Leads do quiz" (banco
    do site) e a aba antiga "Leads Quiz" (Apps Script).
    - only_utm=True: descarta linhas sem nenhuma UTM preenchida.
    - utm_source com "meta"/"facebook"/"fb"/"ig"+campanha = mídia paga; resto = orgânico.
    - utm_content no formato "idCampanha--idConjunto--idAnúncio" (e utm_term = id do
      conjunto) é traduzido para NOME via id_names (colunas de ID do Adveronix).
      Sem ID correspondente, o lead conta nos totais como "(sem campanha)".
    E-mail/nome nunca saem daqui (página pública)."""
    id_names = id_names or {}
    header = rows[0] if rows else []
    idx = header_index(
        header,
        {"date": ["data", "date", "created"], "email": ["email"], "perfil": ["perfil"], **UTM_ALIASES},
        {},
    )
    out, seen, sem_utm, sem_id = [], set(), 0, 0
    for row in rows[1:]:
        if not any((c or "").strip() for c in row):
            continue
        utms = row_utms(row, idx)
        if only_utm and not any(utms.values()):
            sem_utm += 1
            continue
        email = norm(cell(row, idx["email"]))
        if email in EXCLUDED_EMAILS:   # teste interno
            continue
        if email:                      # mesmo e-mail 2x (refez o quiz) conta 1 lead
            if email in seen:
                continue
            seen.add(email)
        at = utm_attrib(utms, id_names)
        sem_id += at.pop("sem_id")
        perfil = cell(row, idx["perfil"]) or "Sem perfil"
        out.append({
            "d": parse_date(cell(row, idx["date"])),
            **at,
            "prof": perfil, "bucket": perfil,
            "q": 0, "utm": 1 if any(utms.values()) else 0, "nm": "—", "em": "—", "ph": "—",
        })
    pagos = sum(1 for x in out if x["src"] == "meta")
    print(f"  leads quiz: {len(out)} lead(s) únicos ({pagos} mídia paga, {len(out) - pagos} orgânico/outros)"
          f"; {sem_utm} linha(s) sem UTM descartadas", file=sys.stderr)
    if sem_id:
        print(f"::warning::{sem_id} lead(s) de mídia paga sem nome de campanha: inclua as colunas "
              f"Campaign ID / Ad Set ID / Ad ID no Adveronix (Página 1) para atribuir por anúncio.",
              file=sys.stderr)
    return out


def quiz_step_index(evento, etapa):
    """Índice em QUIZ_STEPS para um evento do site. Aceita "QuizStart", "quiz_start",
    "FSC | QuizStep_3", "QuizStep" + etapa=3, "step_3", "QuizComplete", "view_gate"…
    None = evento fora do funil (ignorado)."""
    e = re.sub(r"[^a-z0-9]", "", norm(evento).split("|")[-1])
    n = re.sub(r"\D", "", str(etapa or ""))
    m = re.search(r"(\d+)$", e)
    if m and ("step" in e or "etapa" in e or "pergunta" in e):
        n, e = m.group(1), re.sub(r"\d+$", "", e)
    keys = {re.sub(r"[^a-z0-9]", "", k.lower()): i for i, (k, _) in enumerate(QUIZ_STEPS)}
    if e in ("quizstep", "step", "etapa", "pergunta", "quizetapa") and n:
        return keys.get(f"quizstep{int(n)}")
    aliases = {"start": "quizstart", "quizstarted": "quizstart", "inicio": "quizstart",
               "complete": "quizcomplete", "quizcompleted": "quizcomplete", "gate": "viewgate",
               "offer": "viewoffer", "oferta": "viewoffer"}
    return keys.get(aliases.get(e, e))


def build_quiz_events(rows, id_names=None):
    """Aba "Eventos do quiz" -> registros AGREGADOS do funil, já sem session_id
    (página pública). Cada (session_id, etapa) conta 1x, na 1ª data em que
    aconteceu; a sessão herda a 1ª UTM e o 1º home_variant não vazios que tiver.
    Saída: [{d, k (índice em QUIZ_STEPS), v (variante), src, plat, camp, adset, ad, n}]."""
    id_names = id_names or {}
    header = rows[0] if rows else []
    idx = header_index(header, {"date": ["data", "date", "created", "timestamp"],
                                "sess": ["session_id", "session", "sessao"], "ev": ["evento", "event"],
                                "step": ["etapa", "step"], "var": ["home_variant", "variant", "variante"],
                                **UTM_ALIASES}, {})
    if idx["sess"] is None or idx["ev"] is None:
        print("::warning::aba Eventos do quiz sem as colunas session_id/evento — usando as conversões FSC do Meta.",
              file=sys.stderr)
        return None
    sess_info, first = {}, {}      # sessão -> {utms, var}; (sessão, k) -> data
    ignored = 0
    for row in rows[1:]:
        sid = cell(row, idx["sess"])
        if not sid:
            continue
        info = sess_info.setdefault(sid, {"utms": None, "var": ""})
        utms = row_utms(row, idx)
        if info["utms"] is None and any(utms.values()):
            info["utms"] = utms
        if not info["var"]:
            info["var"] = norm(cell(row, idx["var"]))
        k = quiz_step_index(cell(row, idx["ev"]), cell(row, idx["step"]))
        d = parse_date(cell(row, idx["date"]))
        if k is None or not d:
            ignored += k is None
            continue
        if (sid, k) not in first or d < first[(sid, k)]:
            first[(sid, k)] = d
    agg, sem_id = {}, set()
    empty = {k: "" for k in UTM_ALIASES}
    for (sid, k), d in first.items():
        info = sess_info[sid]
        at = utm_attrib(info["utms"] or empty, id_names)
        if at.pop("sem_id"):
            sem_id.add(sid)
        key = (d, k, info["var"] or "—", at["src"], at["plat"], at["camp"], at["adset"], at["ad"])
        agg[key] = agg.get(key, 0) + 1
    out = [{"d": d, "k": k, "v": v, "src": src, "plat": plat, "camp": c, "adset": a, "ad": ad, "n": n}
           for (d, k, v, src, plat, c, a, ad), n in sorted(agg.items())]
    print(f"  eventos quiz: {len(sess_info)} sessão(ões), {len(first)} etapa(s) únicas"
          f"; {ignored} evento(s) fora do funil ignorados", file=sys.stderr)
    if sem_id:
        print(f"::warning::{len(sem_id)} sessão(ões) de mídia paga do quiz sem campanha identificada "
              f"(UTM sem ID do Meta correspondente).", file=sys.stderr)
    return out


def process(meta_rows, sales_rows, leads_quiz_rows=None, only_utm=False, event_rows=None):
    sales = build_sales(sales_rows)

    mheader = meta_rows[0] if meta_rows else []
    midx = header_index(
        mheader,
        {"day": ["day", "data"], "campaign": ["campaign name", "campaign"], "adset": ["ad set name", "adset"],
         "ad": ["ad name"], "spent": ["amount spent", "valor gasto", "gasto"], "impr": ["impressions", "impress"],
         "clicks": ["link clicks", "clicks", "cliques"], "leads": ["leads"],
         "pv": ["landing page views", "page views", "pageviews"],
         # Checkouts = "Initiate Checkouts" do Meta (Adveronix).
         "chk": ["checkouts initiated", "initiate checkout", "adds to cart", "add to cart", "checkouts iniciados", "checkouts"],
         # Link do criativo (ex. Instagram) — coluna opcional adicionada pelo cliente
         # na aba de mídia. Usada na aba Relatório (Top/Piores anúncios) para linkar
         # o anúncio. Aliases cobrem variações do cabeçalho.
         "camp_id": ["campaign id"], "adset_id": ["ad set id", "adset id"], "ad_id": ["ad id"],
         "link": ["creative instagram permalink", "instagram permalink", "permalink",
                  "creative link", "link do anuncio", "link do criativo"]},
        {"day": 0, "campaign": 2, "adset": 3, "ad": 4, "spent": 5, "impr": 6, "clicks": 7, "leads": None, "pv": 8},
    )

    meta = []
    # Anúncio (nome) -> 1 permalink do criativo. "Qualquer um correlato" ao
    # anúncio serve (o mesmo criativo pode rodar em vários dias/conjuntos);
    # guardamos o primeiro link não-vazio encontrado para cada anúncio.
    # colunas das etapas do quiz (conversões "FSC | QuizStep_N" etc.)
    mh_norm = [norm(h) for h in mheader]
    quiz_cols = [next((i for i, h in enumerate(mh_norm) if h.endswith(norm(k))), None) for k, _ in QUIZ_STEPS]
    ad_links = {}
    id_names = {}   # ("camp"|"adset"|"ad", id) -> nome (p/ traduzir UTMs com ID)
    for row in meta_rows[1:]:
        if not any((c or "").strip() for c in row):
            continue
        ad = cell(row, midx["ad"]) or "(sem anúncio)"
        link = cell(row, midx["link"])
        if link and ad not in ad_links:
            ad_links[ad] = link
        camp_name = cell(row, midx["campaign"]) or "(sem campanha)"
        for lvl, col, nm in (("camp", "camp_id", camp_name), ("adset", "adset_id", cell(row, midx["adset"])),
                             ("ad", "ad_id", ad)):
            i = meta_id(cell(row, midx[col])) if midx[col] is not None else ""
            if i and nm:
                id_names.setdefault((lvl, i), nm)
        if not campaign_allowed(camp_name):
            continue
        meta.append({
            "d": parse_date(cell(row, midx["day"])),
            "camp": cell(row, midx["campaign"]) or "(sem campanha)",
            "adset": cell(row, midx["adset"]) or "(sem conjunto)",
            "ad": ad,
            "sp": round(to_float(cell(row, midx["spent"])), 4),
            "im": to_float(cell(row, midx["impr"])),
            "cl": to_float(cell(row, midx["clicks"])),
            "pv": to_float(cell(row, midx["pv"])),
            "ck": to_float(cell(row, midx["chk"])),
            "ml": to_float(cell(row, midx["leads"])),
        })
        qz = [to_float(cell(row, i)) if i is not None else 0 for i in quiz_cols]
        if any(qz):
            meta[-1]["qz"] = qz

    # Leads: neste funil vêm da coluna "Leads" do Meta Ads (não há lista de
    # pessoas). Cada lead vira 1 registro em leads[] (q=0: sem critério de MQL),
    # para o front contar/filtrar/agrupar igual ao template.
    # Se a aba "Leads Quiz" existir (leads_quiz_rows não é None), ela é a fonte
    # de leads: 1 linha = 1 lead real, atribuído por UTM. Senão, cai no "Leads" do Meta.
    leads = build_quiz_leads(leads_quiz_rows, id_names, only_utm) if leads_quiz_rows is not None else []
    for m in (meta if leads_quiz_rows is None else []):
        for _ in range(int(round(m["ml"]))):
            leads.append({"d": m["d"], "src": "meta", "plat": "ig", "camp": m["camp"],
                          "adset": m["adset"], "ad": m["ad"], "prof": "Meta Ads", "bucket": "Meta Ads",
                          "q": 0, "utm": 1, "nm": "—", "em": "—", "ph": "—"})
    events = build_quiz_events(event_rows, id_names) if event_rows else None
    if not events:          # aba vazia/sem colunas -> fallback nas conversões FSC do Meta
        events = None
    sales = [x for x in sales if x["src"] == "org" or campaign_allowed(x["camp"])]
    leads = [x for x in leads if x["src"] == "org" or campaign_allowed(x["camp"])]
    if events is not None:
        events = [x for x in events if x["src"] == "org" or campaign_allowed(x["camp"])]
    leads_lp_total = 0

    unify_names(meta, leads + (events or []), sales, ad_links)

    dates = sorted({d for d in (
        [l["d"] for l in leads if l["d"]] + [m["d"] for m in meta if m["d"]] + [s["d"] for s in sales if s["d"]]
    )})
    now_brt = datetime.now(BRT)
    return {
        "build": {
            "generated_at_brt": now_brt.strftime("%d/%m/%Y %H:%M"),
            "build_id": datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S"),
            "today": now_brt.strftime("%Y-%m-%d"),
            "date_min": dates[0] if dates else None,
            "date_max": dates[-1] if dates else None,
            "tax_factor": TAX_FACTOR,
            # etapas do quiz (rótulos, na ordem) + se as colunas existem na Página 1
            "quiz_steps": [lbl for _, lbl in QUIZ_STEPS],
            "quiz_cols": sum(1 for i in quiz_cols if i is not None),
            # fonte do funil do quiz: "eventos" (aba Eventos do quiz) ou "fsc" (conversões do Meta)
            "quiz_src": "eventos" if events is not None else "fsc",
            # config da aba Relatório (lida pelo front)
            "sample_min_spend": SAMPLE_MIN_SPEND,
            "sample_min_mqls": SAMPLE_MIN_MQLS,
            "top_ads_n": TOP_ADS_N,
            # metas & parâmetros (defaults do painel editável; None = não definida)
            "meta_cpmql": META_CPMQL,
            "meta_cac": META_CAC,
            "volume_min_amostral": VOLUME_MIN_AMOSTRAL,
            "n_dias_corte": N_DIAS_CORTE,
            # referência apenas (não usado na UI): total da fonte antiga "Leads LP".
            "leads_lp_total": leads_lp_total,
        },
        "leads": leads,
        "meta": meta,
        "sales": sales,
        # Eventos do quiz agregados (só quando a aba existe); sem session_id.
        "quiz_events": events or [],
        # Anúncio -> permalink do criativo (aba Relatório).
        "ad_links": ad_links,
        # Insights de Tráfego (texto pré-escrito, lido de relatorios.json). Preenchido
        # em main() via load_briefings(); fica {} se relatorios.json não existir.
        "briefings": {},
    }


# --------------------------------------------------------------------------- #
# Insights de Tráfego (aba Relatório)
# --------------------------------------------------------------------------- #
def load_briefings(path: str) -> dict:
    """Lê build/relatorios.json. Estrutura:
        {"generated_at": "...", "periodos": {"<preset>": {"html": "..."}, ...}}
    Retorna o dict inteiro (ou {} se o arquivo não existir/for inválido).
    A geração NÃO acontece aqui — este build só lê o texto já pronto, sem
    chamar nenhuma API (custo zero no build/no navegador)."""
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else {}
    except (ValueError, OSError):
        return {}


# --------------------------------------------------------------------------- #
# Render
# --------------------------------------------------------------------------- #
def render(data, template_path):
    # A dashboard e montada a partir de arquivos separados (visual x logica):
    #   template.html          -> esqueleto HTML (placeholders __STYLES__/__APP_JS__)
    #   identidade-visual.css  -> TODAS as cores (edite aqui p/ mexer so em cor)
    #   estilos.css            -> layout/componentes
    #   app.js                 -> logica + renderizacao
    # Esta funcao so COSTURA os arquivos e injeta os dados; nao altera nada deles.
    base = os.path.dirname(os.path.abspath(template_path))

    def readf(name):
        with open(os.path.join(base, name), "r", encoding="utf-8") as f:
            return f.read()

    with open(template_path, "r", encoding="utf-8") as f:
        tpl = f.read()
    styles = readf("identidade-visual.css") + "\n" + readf("estilos.css")
    tpl = tpl.replace("__STYLES__", styles)
    tpl = tpl.replace("__APP_JS__", readf("app.js"))
    tpl = tpl.replace("__DATA_JSON__", json.dumps(data, ensure_ascii=False))
    tpl = tpl.replace("__BUILD_ID__", data["build"]["build_id"])
    tpl = tpl.replace("__GENERATED_BRT__", data["build"]["generated_at_brt"])
    return tpl


def list_tabs(sid: str = SPREADSHEET_ID) -> dict:
    """{nome da aba: gid} lido da visualização pública da planilha. Assim abas
    recriadas (gid novo) são achadas pelo NOME. {} se não conseguir ler."""
    url = f"https://docs.google.com/spreadsheets/d/{sid}/htmlview"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "dash-template-bot/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:  # rede/Google instável: segue com os gids fixos
        print(f"::warning::[list_tabs] não consegui listar as abas ({exc!r}); usando gids fixos.", file=sys.stderr)
        return {}
    tabs = {m.group(1): m.group(2) for m in re.finditer(r'\{name: "([^"]+)", pageUrl: "[^"]*gid=(\d+)', html)}
    print(f"  abas na planilha: {tabs}", file=sys.stderr)
    return tabs


def find_tab(tabs: dict, name: str):
    """gid da aba pelo nome (sem caixa/acentos/espaços extras), ou None."""
    want = norm(name)
    return next((gid for n, gid in tabs.items() if norm(n) == want), None)


def load_data(meta_file=None, sales_file=None, leads_quiz_file=None, events_file=None):
    """Lê as abas (ou CSVs locais) e devolve o dict de dados do process().
    Leads: 1º a planilha "Leads do quiz" (só linhas com UTM); se não der para ler,
    a aba "Leads Quiz" da planilha do dashboard; senão a coluna Leads do Meta."""
    local = bool(meta_file or sales_file or leads_quiz_file or events_file)
    tabs = {} if local else list_tabs()
    gid_sales = find_tab(tabs, TAB_SALES) or GID_SALES
    meta_rows = load_rows(EXPORT_URL.format(sid=SPREADSHEET_ID, gid=GID_META), meta_file)
    sales_rows = load_rows(EXPORT_URL.format(sid=SPREADSHEET_ID, gid=gid_sales), sales_file)
    quiz_rows, only_utm, event_rows = None, True, None
    if events_file:
        event_rows = read_csv_file(events_file)
    if leads_quiz_file:
        quiz_rows = read_csv_file(leads_quiz_file)
    elif not local:
        leads_tabs = list_tabs(LEADS_SPREADSHEET_ID)
        gid_events = find_tab(leads_tabs, TAB_EVENTS)
        if gid_events:
            event_rows = fetch_csv(EXPORT_URL.format(sid=LEADS_SPREADSHEET_ID, gid=gid_events)) or None
        gid_leads = find_tab(leads_tabs, TAB_LEADS) or GID_LEADS
        quiz_rows = fetch_csv(EXPORT_URL.format(sid=LEADS_SPREADSHEET_ID, gid=gid_leads)) or None
        if quiz_rows is None:
            gid_quiz = find_tab(tabs, TAB_LEADS_QUIZ)
            if gid_quiz:
                quiz_rows, only_utm = fetch_csv(EXPORT_URL.format(sid=SPREADSHEET_ID, gid=gid_quiz)), False
            else:
                print("::warning::planilha de leads do quiz não lida: leads vêm da coluna Leads do Meta.",
                      file=sys.stderr)
    return process(meta_rows, sales_rows, quiz_rows, only_utm, event_rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--meta-file", help="CSV local da aba Leads (Meta Ads / Adveronix)")
    ap.add_argument("--sales-file", help="CSV local da aba Compradores")
    ap.add_argument("--leads-quiz-file", help="CSV local da planilha Leads do quiz")
    ap.add_argument("--events-file", help="CSV local da aba Eventos do quiz")
    ap.add_argument("--template", default="build/template.html")
    ap.add_argument("--out", default="dist/index.html")
    args = ap.parse_args()

    data = load_data(args.meta_file, args.sales_file, args.leads_quiz_file, args.events_file)

    # Insights de Tráfego (texto pré-escrito) — lidos do arquivo versionado ao
    # lado do template. Sem chamada de API no build.
    briefings_path = os.path.join(os.path.dirname(os.path.abspath(args.template)), "relatorios.json")
    data["briefings"] = load_briefings(briefings_path)

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(render(data, args.template))

    b = data["build"]
    vd = sum(s["vendas"] for s in data["sales"])
    fat = sum(s["fat"] for s in data["sales"])
    print("== build ok ==", file=sys.stderr)
    print(f"  periodo   : {b['date_min']} -> {b['date_max']}", file=sys.stderr)
    print(f"  leads     : {len(data['leads'])}", file=sys.stderr)
    print(f"  vendas    : {vd}  faturamento: R$ {fat:,.2f}", file=sys.stderr)
    print(f"  meta      : {len(data['meta'])} linhas", file=sys.stderr)
    print(f"  out       : {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
