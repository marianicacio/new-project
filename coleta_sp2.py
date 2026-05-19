"""
coleta_sp.py — Scraper e transformador de dados de coleta de lixo de São Paulo.

Coleta dias e horários de coleta domiciliar (comum) e seletiva (reciclável)
do site oficial da Prefeitura de São Paulo (coleta.prefeitura.sp.gov.br),
para uma lista de CEPs, e gera arquivos .json e .csv.

USO BÁSICO
----------
    # 1. Instalar dependências (uma única vez):
    pip install playwright httpx
    playwright install chromium

    # 2. Rodar:
    python coleta_sp.py --ceps ceps.txt --out coletas.json

    # ou passar CEPs direto na linha de comando:
    python coleta_sp.py --cep 01006000 --cep 04094050 --out coletas.json

    # ou usar a lista de CEPs de amostra embutida (centro/zonas variadas):
    python coleta_sp.py --amostra --out coletas.json

    # também gerar CSV compatível com Excel:
    python coleta_sp.py --amostra --out coletas.json --csv

OPÇÕES PRINCIPAIS
-----------------
    --ceps ARQUIVO      Lê CEPs (um por linha) de um arquivo .txt
    --cep CEP           Adiciona um CEP individual (pode repetir)
    --amostra           Usa lista interna de ~16 CEPs cobrindo regiões variadas
    --out ARQUIVO       Caminho do .json de saída (padrão: coletas.json)
    --csv               Também salva um .csv compatível com Excel
    --concorrencia N    Quantos CEPs em paralelo (padrão: 3)
    --headless          Rodar sem janela (padrão: ligado; use --no-headless p/ debugar)
    --timeout S         Timeout por consulta em segundos (padrão: 30)
    --enriquecer-viacep Inclui bairro/cidade vindos do ViaCEP (chamada extra)

FORMATO DE SAÍDA (.json)
------------------------
    [
      {
        "cep": "01006-000",
        "bairro": "Sé",
        "dados_coleta": {
          "comum":      {"dias": [1,2,3,4,5,6], "horario": "22:40 - 01:30"},
          "reciclavel": {"dias": [5],            "horario": "09:30"}
        }
      }
    ]

FORMATO DE SAÍDA (.csv — compatível com Excel)
-----------------------------------------------
    cep,bairro,dados_coleta
    01006-000,Sé,"{""comum"": {""dias"": [1,2,3,4,5,6], ""horario"": ""22:40 - 01:30""}, ...}"

NOTAS IMPORTANTES
-----------------
- Mapeamento de dias: 1=Segunda, 2=Terça, 3=Quarta, 4=Quinta, 5=Sexta, 6=Sábado, 7=Domingo.
- Apenas dias com célula preenchida (horário real) são incluídos no array "dias".
- CEPs com erro são reportados no terminal mas não entram no arquivo de saída.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

try:
    from playwright.async_api import async_playwright, TimeoutError as PWTimeout, Page
except ImportError:
    sys.exit("ERRO: Playwright não está instalado. Rode: pip install playwright && playwright install chromium")

try:
    import httpx  # type: ignore
except ImportError:
    httpx = None  # type: ignore


# ────────────────────────────────────────────────────────────────────────────────
# Constantes
# ────────────────────────────────────────────────────────────────────────────────

URL_PORTAL = "https://coleta.prefeitura.sp.gov.br/"
VIACEP_URL = "https://viacep.com.br/ws/{cep}/json/"
TZ_SP = timezone(timedelta(hours=-3))

CATABAGULHO_URL_MAP: dict[str, str] = {
    # CENTRO
    "se":                        "https://sustentare.saclimpeza2.com.br/mapa/",
    # ZONA LESTE
    "aricanduva":                "https://locatsp.saclimpeza2.com.br/mapa/index-50.php",
    "aricanduva/formosa/carrao": "https://locatsp.saclimpeza2.com.br/mapa/index-50.php",
    "cidade tiradentes":         "https://corpussp.saclimpeza2.com.br/mapa/",
    "ermelino matarazzo":        "https://corpussp.saclimpeza2.com.br/mapa/",
    "guaianases":                "https://corpussp.saclimpeza2.com.br/mapa/",
    "itaim paulista":            "https://corpussp.saclimpeza2.com.br/mapa/",
    "itaquera":                  "https://corpussp.saclimpeza2.com.br/mapa/",
    "mooca":                     "https://splurbambiental.saclimpeza2.com.br/mapa/",
    "penha":                     "https://corpussp.saclimpeza2.com.br/mapa/",
    "sao mateus":                "https://locatsp.saclimpeza2.com.br/mapa/index-50.php",
    "sao miguel":                "https://corpussp.saclimpeza2.com.br/mapa/",
    "sao miguel paulista":       "https://corpussp.saclimpeza2.com.br/mapa/",
    "sapopemba":                 "https://locatsp.saclimpeza2.com.br/mapa/index-50.php",
    "vila prudente":             "https://locatsp.saclimpeza2.com.br/mapa/index-50.php",
    # ZONA NORTE
    "casa verde":                "https://limpebrassp.saclimpeza2.com.br/mapa/",
    "freguesia/brasilandia":     "https://spurbano.saclimpeza2.com.br/mapa/",
    "freguesia do o":            "https://spurbano.saclimpeza2.com.br/mapa/",
    "jacana/tremembe":           "https://limpebrassp.saclimpeza2.com.br/mapa/",
    "perus":                     "https://spurbano.saclimpeza2.com.br/mapa/",
    "pirituba/jaragua":          "https://spurbano.saclimpeza2.com.br/mapa/",
    "santana/tucuruvi":          "https://limpebrassp.saclimpeza2.com.br/mapa/",
    "vila maria/vila guilherme": "https://limpebrassp.saclimpeza2.com.br/mapa/",
    # ZONA OESTE
    "butanta":                   "https://constroeste.saclimpeza2.com.br/mapa/",
    "lapa":                      "https://ecossambiental.saclimpeza2.com.br/mapa/",
    "pinheiros":                 "https://ecossambiental.saclimpeza2.com.br/mapa/",
    # ZONA SUL
    "campo limpo":               "https://constroeste.saclimpeza2.com.br/mapa/",
    "capela do socorro":         "https://ecosampa.saclimpeza2.com.br/mapa/",
    "cidade ademar":             "https://cplu.saclimpeza2.com.br/mapa/",
    "ipiranga":                  "https://cplu.saclimpeza2.com.br/mapa/",
    "jabaquara":                 "https://cplu.saclimpeza2.com.br/mapa/",
    "mboi mirim":                "https://ecosampa.saclimpeza2.com.br/mapa/",
    "m'boi mirim":               "https://ecosampa.saclimpeza2.com.br/mapa/",
    "parelheiros":               "https://ecosampa.saclimpeza2.com.br/mapa/",
    "santo amaro":               "https://constroeste.saclimpeza2.com.br/mapa/",
    "vila mariana":              "https://ecossambiental.saclimpeza2.com.br/mapa/",
}

# Normalise helper used internally
def _norm_subpref(s: str) -> str:
    """Lower-case, strip accents, collapse spaces — for dict lookup."""
    s = s.lower().strip()
    for src, dst in [
        ("ç","c"),("á","a"),("â","a"),("ã","a"),("é","e"),("ê","e"),
        ("í","i"),("ó","o"),("ô","o"),("ú","u"),("ü","u"),
    ]:
        s = s.replace(src, dst)
    return re.sub(r"\s+", " ", s)


# ════════════════════════════════════════════════════════════════════════════════
# NEW FUNCTION — Catabagulho lookup via Playwright
# ════════════════════════════════════════════════════════════════════════════════

async def buscar_catabagulho(
    browser,
    cep: str,
    subprefeitura: str,
    timeout: float = 30,
) -> dict[str, Any]:
    """
    Opens the correct concessionária web-app for the given subprefeitura,
    searches by CEP and extracts the Cata-Bagulho schedule row.

    Returns a dict like:
        {"dias": [3], "horario": "07:00 - 15:00", "proximo": {"dia": 3, "nome": "Quarta-feira"}}
    or an empty dict {} if not found / on error.

    Strategy
    --------
    Each concessionária hosts a Leaflet/React page at a saclimpeza2.com.br
    subdomain.  The page has a text input (CEP or address) and renders a
    results panel with service rows.  We:
      1. Navigate to the URL.
      2. Fill the CEP into whatever text input we find.
      3. Wait for a results panel.
      4. Look for a row mentioning "bagulho" or "volumoso".
      5. Extract days + time from that row via _parse_catabagulho_resultado().
    """
    norm = _norm_subpref(subprefeitura)
    url = None
    for key, val in CATABAGULHO_URL_MAP.items():
        if norm == key or norm.startswith(key) or key in norm:
            url = val
            break

    if not url:
        return {}

    ctx  = await browser.new_context()
    page = await ctx.new_page()
    result: dict[str, Any] = {}

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout * 1000))
        await page.wait_for_timeout(2000)          # JS apps need render time

        # ── Accept cookie banners if present ──────────────────────────────
        for sel in ['button:has-text("Aceitar")', 'button:has-text("OK")',
                    'button:has-text("Concordo")']:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=1000):
                    await btn.click()
                    await page.wait_for_timeout(400)
                    break
            except Exception:
                pass

        # ── Se houver iframe, tenta navegar dentro dele ───────────────────
        frames = page.frames
        target_frame = page
        for frame in frames:
            frame_url = frame.url
            if frame_url and ("saclimpeza2" in frame_url or "mapa" in frame_url):
                # Usa page principal mesmo — saclimpeza2 renderiza direto
                break

        # ── Find the search input ─────────────────────────────────────────
        input_selectors = [
            'input[placeholder*="CEP" i]',
            'input[placeholder*="cep" i]',
            'input[placeholder*="endere" i]',
            'input[placeholder*="rua" i]',
            'input[placeholder*="busca" i]',
            'input[placeholder*="pesqui" i]',
            'input[type="text"]',
            'input[type="search"]',
        ]
        inp = None
        for sel in input_selectors:
            try:
                loc = target_frame.locator(sel).first
                await loc.wait_for(state="visible", timeout=2000)
                inp = loc
                break
            except Exception:
                continue

        if inp is None:
            return {}

        # Tenta CEP completo; fallback para 5 primeiros dígitos
        for query in [cep.replace("-", ""), cep, cep[:5]]:
            await inp.triple_click()
            await page.wait_for_timeout(200)
            await inp.fill(query)
            await page.wait_for_timeout(300)
            await inp.press("Enter")

            # Tenta também clicar em botão de busca se houver
            for btn_sel in [
                'button[type="submit"]',
                'button:has-text("Buscar")',
                'button:has-text("Pesquisar")',
                'button:has-text("OK")',
                '[class*="search" i] button',
                '[class*="busca" i] button',
            ]:
                try:
                    btn = target_frame.locator(btn_sel).first
                    if await btn.is_visible(timeout=500):
                        await btn.click()
                        break
                except Exception:
                    pass

            # Aguarda resultado ou mensagem de não-encontrado
            try:
                await page.wait_for_function(
                    """() => {
                        const t = document.body.innerText.toLowerCase();
                        return t.includes('bagulho') || t.includes('volumoso')
                            || t.includes('não encontrado') || t.includes('nao encontrado')
                            || t.includes('sem resultado') || t.includes('nenhum resultado');
                    }""",
                    timeout=int(min(timeout, 15) * 1000),
                )
            except Exception:
                pass

            # Aguarda um pouco mais para renderização completa
            await page.wait_for_timeout(1000)

            body = await page.locator("body").inner_text()
            result = _parse_catabagulho_resultado(body)
            if result:
                break

    except Exception as e:
        print(f"  [catabagulho] erro para {cep}: {e!r}", flush=True)
    finally:
        await ctx.close()

    return result


def _parse_catabagulho_resultado(body_text: str) -> dict[str, Any]:
    """
    Scans body text for a Cata-Bagulho schedule entry.

    The concessionária apps render rows like:
        "Cata-Bagulho   Quarta-feira   07:00 às 15:00"
    or
        "Cata-Bagulho: Quarta | 7h às 15h"

    Returns {"dias": [...], "horario": "...", "proximo": {"dia": N, "nome": "..."}} or {}.
    """
    from datetime import datetime, timezone, timedelta

    # Mapa número → nome do dia (ISO: 1=segunda … 7=domingo)
    NUM_PARA_DIA = {
        1: "Segunda-feira", 2: "Terça-feira", 3: "Quarta-feira",
        4: "Quinta-feira",  5: "Sexta-feira", 6: "Sábado", 7: "Domingo",
    }

    lines = body_text.splitlines()
    for i, line in enumerate(lines):
        low = line.lower()
        if "bagulho" not in low and "volumoso" not in low:
            continue

        # Reúne essa linha + as 3 seguintes para contexto
        bloco = " ".join(lines[i : i + 4])

        dias    = parse_dias(bloco)        # type: ignore[name-defined]  # reusa parser existente
        horario = parse_horario(bloco)     # type: ignore[name-defined]  # reusa parser existente

        # Se parse_dias não encontrou, tenta no bloco expandido (até 6 linhas)
        if not dias:
            bloco_ext = " ".join(lines[max(0, i-1) : i + 6])
            dias    = parse_dias(bloco_ext)    # type: ignore[name-defined]
            horario = parse_horario(bloco_ext) or horario  # type: ignore[name-defined]

        if not dias:
            continue

        dias_sorted = sorted(dias)

        # ── Calcula o próximo dia de cata-bagulho a partir de hoje (SP) ──
        TZ_SP = timezone(timedelta(hours=-3))
        hoje_iso = datetime.now(TZ_SP).isoweekday()   # 1=seg … 7=dom

        proximo_dia = None
        # Procura o próximo dia >= hoje; se nenhum, pega o primeiro da semana seguinte
        for d in sorted(dias_sorted):
            if d >= hoje_iso:
                proximo_dia = d
                break
        if proximo_dia is None:
            proximo_dia = dias_sorted[0]   # volta para o início da semana

        return {
            "dias":    dias_sorted,
            "horario": horario or "",
            "proximo": {
                "dia":  proximo_dia,
                "nome": NUM_PARA_DIA.get(proximo_dia, ""),
            },
        }

    return {}


# Mapeamento canônico de dias da semana → número (segunda=1 ... domingo=7).
# Cobre: nomes completos, abreviações, com/sem acento, variantes do site da prefeitura.
DIA_PARA_NUM: dict[str, int] = {
    # Segunda
    "segunda": 1, "segunda-feira": 1, "seg": 1, "2a": 1, "2ª": 1,
    # Terça
    "terca": 2, "terça": 2, "terca-feira": 2, "terça-feira": 2, "ter": 2, "3a": 2, "3ª": 2,
    # Quarta
    "quarta": 3, "quarta-feira": 3, "qua": 3, "4a": 3, "4ª": 3,
    # Quinta
    "quinta": 4, "quinta-feira": 4, "qui": 4, "5a": 4, "5ª": 4,
    # Sexta
    "sexta": 5, "sexta-feira": 5, "sex": 5, "6a": 5, "6ª": 5,
    # Sábado
    "sabado": 6, "sábado": 6, "sab": 6, "sáb": 6,
    # Domingo
    "domingo": 7, "dom": 7,
}

# CEPs de amostra cobrindo subprefeituras variadas.
AMOSTRA_CEPS = [
    # Centro / Sé (Loga)
    "01006000", "01310100", "01001000",
    # Norte (Loga)
    "02011000", "02403000", "02516000",
    # Oeste (Loga)
    "05409000", "05435040", "01452000",
    # Leste norte (Loga: Mooca, Penha)
    "03178200", "03601000",
    # Sul (Ecourbis)
    "04094050", "04547000", "05612001",
    # Leste sul (Ecourbis: Itaquera, S. Mateus)
    "08210000", "03977000",
]


# ────────────────────────────────────────────────────────────────────────────────
# Helpers de formatação
# ────────────────────────────────────────────────────────────────────────────────

def normalizar_cep(cep: str) -> str:
    """Remove não-dígitos e zero-preenche para 8 chars. '01006-000' → '01006000'."""
    return re.sub(r"\D", "", cep).zfill(8)


def formatar_cep(cep: str) -> str:
    """Adiciona o hífen padrão. '01006000' → '01006-000'."""
    c = re.sub(r"\D", "", cep).zfill(8)
    return f"{c[:5]}-{c[5:]}"


# ────────────────────────────────────────────────────────────────────────────────
# Parsers
# ────────────────────────────────────────────────────────────────────────────────

def parse_dias(texto: str) -> list[int]:
    """
    Converte texto livre em lista de dias (fallback — usado apenas onde não há
    tabela estruturada linha-a-linha).
    """
    if not texto:
        return []
    t = texto.lower().strip()
    t = re.sub(r"\s+", " ", t)

    if "diariament" in t or "todos os dias" in t:
        excluidos: set[int] = set()
        m = re.search(r"exceto\s+([a-zçáéíóúãâê\- ,]+)", t)
        if m:
            for token in re.split(r"[,\s]+|\be\b", m.group(1)):
                token = token.strip().rstrip(".")
                if token in DIA_PARA_NUM:
                    excluidos.add(DIA_PARA_NUM[token])
        return [d for d in range(1, 8) if d not in excluidos]

    m_range = re.search(
        r"(?:de\s+)?([a-zçáéíóúãâê\-]+)\s+(?:a|à|até)\s+([a-zçáéíóúãâê\-]+)", t
    )
    if m_range:
        ini, fim = m_range.group(1), m_range.group(2)
        if ini in DIA_PARA_NUM and fim in DIA_PARA_NUM:
            a, b = DIA_PARA_NUM[ini], DIA_PARA_NUM[fim]
            if a <= b:
                return list(range(a, b + 1))

    tokens = re.split(r"[,;/]|\s+e\s+|\s{2,}", t)
    dias = []
    for tok in tokens:
        tok = tok.strip().rstrip(".").strip()
        if tok in DIA_PARA_NUM:
            d = DIA_PARA_NUM[tok]
            if d not in dias:
                dias.append(d)
    dias.sort()
    return dias


def parse_horario(texto: str) -> str:
    """
    Normaliza horários para formato 24h.
        "22:40 às 01:30"  → "22:40 - 01:30"
        "das 9h30 às 11h" → "09:30 - 11:00"
        "09:30"           → "09:30"
        ""                → ""
    """
    if not texto:
        return ""
    t = texto.strip()
    padroes_hora = re.findall(r"(\d{1,2})\s*[h:]\s*(\d{0,2})", t)
    if not padroes_hora:
        return ""
    horas = []
    for h, m in padroes_hora:
        h_int = int(h)
        m_int = int(m) if m else 0
        if 0 <= h_int <= 23 and 0 <= m_int <= 59:
            horas.append(f"{h_int:02d}:{m_int:02d}")
    if not horas:
        return ""
    if len(horas) == 1:
        return horas[0]
    return f"{horas[0]} - {horas[1]}"


def _celula_tem_coleta(texto: str) -> bool:
    """
    Retorna True apenas se a célula indica coleta real.
    Rejeita: string vazia, traços/hifens, asteriscos, 'não' e variantes.
    """
    t = texto.strip()
    if not t:
        return False
    if re.fullmatch(r"[-–—*\s]+", t):
        return False
    if re.search(r"\bn[ãa]o\b", t, re.I):
        return False
    return True


# ────────────────────────────────────────────────────────────────────────────────
# Scraping
# ────────────────────────────────────────────────────────────────────────────────

async def aceitar_cookies(page: Page) -> None:
    """O site exibe um banner de cookies que cobre o botão Consultar."""
    for seletor in [
        'button:has-text("Aceitar tudo")',
        'button:has-text("Aceitar todos")',
        'button:has-text("Aceitar")',
        'a:has-text("Aceitar tudo")',
    ]:
        try:
            btn = page.locator(seletor).first
            if await btn.is_visible(timeout=1500):
                await btn.click()
                await page.wait_for_timeout(400)
                return
        except (PWTimeout, Exception):
            continue


async def consultar_cep(page: Page, cep: str, timeout: float) -> dict[str, Any] | None:
    """Faz uma consulta no portal e retorna o dict com dados extraídos."""
    cep = normalizar_cep(cep)
    await page.goto(URL_PORTAL, wait_until="domcontentloaded", timeout=int(timeout * 1000))
    await aceitar_cookies(page)

    input_seletores = [
        'input[placeholder*="CEP" i]',
        'input[placeholder*="cep" i]',
        'input[name*="cep" i]',
        'input[id*="cep" i]',
        'input[type="text"]',
    ]
    cep_input = None
    for sel in input_seletores:
        try:
            loc = page.locator(sel).first
            await loc.wait_for(state="visible", timeout=3000)
            cep_input = loc
            break
        except (PWTimeout, Exception):
            continue
    if cep_input is None:
        return {"_erro": "input de CEP não encontrado"}

    await cep_input.fill(cep)

    consultar_seletores = [
        'button:has-text("Consultar")',
        'a:has-text("Consultar")',
        'input[type="submit"][value*="Consultar" i]',
        'input[type="button"][value*="Consultar" i]',
    ]
    clicked = False
    for sel in consultar_seletores:
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=2000):
                await btn.click()
                clicked = True
                break
        except (PWTimeout, Exception):
            continue
    if not clicked:
        await cep_input.press("Enter")

    try:
        await page.wait_for_function(
            """() => {
                const txt = document.body.innerText;
                return /Logradouro:\\s*\\S+/i.test(txt)
                    || /CEP não encontrado/i.test(txt)
                    || /Nenhum resultado/i.test(txt);
            }""",
            timeout=int(timeout * 1000),
        )
    except PWTimeout:
        return {"_erro": "timeout esperando resultado", "cep": cep}

    body_text = await page.locator("body").inner_text()
    if re.search(r"CEP n[ãa]o encontrado|Nenhum resultado", body_text, re.I):
        return {"_erro": "cep não encontrado no portal", "cep": cep}

    return await extrair_resultados(page, body_text, cep)


async def extrair_resultados(page, body_text: str, cep: str) -> dict[str, Any]:  # type: ignore[override]
    """
    IMPROVED version — replaces the original extrair_resultados().

    Changes vs original:
    • Header row detection: a row is a header if ALL cells are <th> or if the
      first cell's text matches a known heading keyword (Dia, Período, etc.)
      that is NOT in DIA_PARA_NUM — this prevents the first data column from
      being skipped when the table has an unusual layout.
    • Explicit "rua" / "logradouro" capture added to output dict.
    • Both the raw rotulo and its accent-stripped form are tried in DIA_PARA_NUM.
    • Per-day schedule captured correctly: each day's cell text is parsed
      independently, so different days can have different horários.
    • col_index detection: scans the header row to locate which column index
      corresponds to "Domiciliar" and which to "Seletiva/Reciclável", making
      the parser robust to tables with extra columns (e.g. "Cata-Bagulho" column).
    """
    out: dict[str, Any] = {"cep": cep}

    # ── Textual metadata ──────────────────────────────────────────────────────
    for chave, label in [
        ("logradouro",   "Logradouro:"),
        ("subprefeitura","Subprefeitura:"),
        ("bairro",       "Bairro:"),
        ("distrito",     "Distrito:"),
    ]:
        m = re.search(rf"{re.escape(label)}\s*(.+)", body_text)
        if m:
            out[chave] = m.group(1).split("\n")[0].strip()

    out["concessionaria"] = inferir_concessionaria(out.get("subprefeitura", ""))  # type: ignore[name-defined]

    # ── Locate the schedule table ─────────────────────────────────────────────
    try:
        tabelas = page.locator("table")
        n_tabelas = await tabelas.count()
        tabela_alvo = None

        for i in range(n_tabelas):
            t = tabelas.nth(i)
            try:
                cab = (await t.inner_text()).lower()
                if "domiciliar" in cab and ("seletiva" in cab or "recicl" in cab):
                    tabela_alvo = t
                    break
            except Exception:
                continue

        if tabela_alvo is None:
            out["_erro"] = "tabela de horários não encontrada"
            return out

        # ── Detect column positions from header row ───────────────────────
        linhas = tabela_alvo.locator("tr")
        n_linhas = await linhas.count()

        idx_comum    = 1   # defaults (fallback: col 1 = Domiciliar, col 2 = Seletiva)
        idx_reciclavel = 2
        idx_catab    = None  # cata-bagulho column, if present

        # Scan first 3 rows looking for a header row
        for i in range(min(3, n_linhas)):
            celulas = linhas.nth(i).locator("th, td")
            n_c = await celulas.count()
            ths = linhas.nth(i).locator("th")
            n_th = await ths.count()

            # Consider it a header row if ≥2 cells are <th>
            if n_th < 2:
                continue

            texts = [(await celulas.nth(j).inner_text()).strip().lower() for j in range(n_c)]
            for j, txt in enumerate(texts):
                if "domiciliar" in txt or "comum" in txt:
                    idx_comum = j
                elif "seletiva" in txt or "recicl" in txt:
                    idx_reciclavel = j
                elif "bagulho" in txt or "volumoso" in txt:
                    idx_catab = j
            break   # only use first detected header row

        # ── Parse data rows ───────────────────────────────────────────────
        periodo_comum      = ""
        periodo_reciclavel = ""
        dias_comum: list[int]          = []
        dias_reciclavel: list[int]     = []
        horarios_comum: list[str]      = []
        horarios_reciclavel: list[str] = []
        catab_dias: list[int]          = []
        catab_horarios: list[str]      = []

        for i in range(n_linhas):
            celulas = linhas.nth(i).locator("th, td")
            n_c = await celulas.count()

            # Skip rows that don't have enough columns
            if n_c <= max(idx_comum, idx_reciclavel):
                continue

            celulas_txt = [
                (await celulas.nth(j).inner_text()).strip()
                for j in range(n_c)
            ]

            rotulo_raw  = celulas_txt[0]
            rotulo      = rotulo_raw.lower().rstrip(":").strip()
            col_comum   = celulas_txt[idx_comum]   if idx_comum   < n_c else ""
            col_recic   = celulas_txt[idx_reciclavel] if idx_reciclavel < n_c else ""
            col_catab   = celulas_txt[idx_catab]   if (idx_catab and idx_catab < n_c) else ""

            # ── "Período" row ────────────────────────────────────────────
            if re.search(r"per[ií]odo", rotulo):
                periodo_comum      = col_comum
                periodo_reciclavel = col_recic
                continue

            # ── Skip pure header rows (all cells are <th>) ───────────────
            ths_row = linhas.nth(i).locator("th")
            n_th_row = await ths_row.count()
            if n_th_row == n_c:
                continue   # all-<th> row = header, skip

            # ── Normalise rotulo for day lookup ──────────────────────────
            rotulo_norm = (
                rotulo
                .replace("ç","c").replace("á","a").replace("â","a")
                .replace("ã","a").replace("é","e").replace("ê","e")
                .replace("í","i").replace("ó","o").replace("ô","o")
                .replace("ú","u").replace("ü","u")
            )
            # Strip anything after a space for abbreviated forms (e.g. "seg.")
            rotulo_short = rotulo_norm.split()[0].rstrip(".")

            dia_num = (
                DIA_PARA_NUM.get(rotulo)        # type: ignore[name-defined]
                or DIA_PARA_NUM.get(rotulo_norm)  # type: ignore[name-defined]
                or DIA_PARA_NUM.get(rotulo_short)  # type: ignore[name-defined]
            )
            if dia_num is None:
                # Not a weekday row — not an error, just a non-day row
                continue

            # ── Domiciliar ───────────────────────────────────────────────
            # Só adiciona o dia se a célula TEM coleta E tem horário definido
            if _celula_tem_coleta(col_comum) and dia_num not in dias_comum:  # type: ignore[name-defined]
                h = parse_horario(col_comum)   # type: ignore[name-defined]
                # Exige horário preenchido para confirmar que há coleta nesse dia
                if h:
                    dias_comum.append(dia_num)
                    if h not in horarios_comum:
                        horarios_comum.append(h)
                else:
                    # Aceita sem horário só se a célula tiver texto explícito de coleta
                    col_txt = col_comum.strip().lower()
                    if col_txt and col_txt not in ("-", "–", "—", "x", "não", "nao", ""):
                        dias_comum.append(dia_num)

            # ── Seletiva ─────────────────────────────────────────────────
            if _celula_tem_coleta(col_recic) and dia_num not in dias_reciclavel:  # type: ignore[name-defined]
                h = parse_horario(col_recic)   # type: ignore[name-defined]
                if h:
                    dias_reciclavel.append(dia_num)
                    if h not in horarios_reciclavel:
                        horarios_reciclavel.append(h)
                else:
                    col_txt = col_recic.strip().lower()
                    if col_txt and col_txt not in ("-", "–", "—", "x", "não", "nao", ""):
                        dias_reciclavel.append(dia_num)

            # ── Cata-Bagulho (inline column, se a tabela tiver essa coluna) ──
            if col_catab and _celula_tem_coleta(col_catab) and dia_num not in catab_dias:  # type: ignore[name-defined]
                h = parse_horario(col_catab)   # type: ignore[name-defined]
                if h:
                    catab_dias.append(dia_num)
                    if h not in catab_horarios:
                        catab_horarios.append(h)

        out["comum"] = {
            "dias":    sorted(dias_comum),
            "horario": horarios_comum[0] if horarios_comum else "",
            "periodo": periodo_comum,
        }
        out["reciclavel"] = {
            "dias":    sorted(dias_reciclavel),
            "horario": horarios_reciclavel[0] if horarios_reciclavel else "",
            "periodo": periodo_reciclavel,
        }
        # Inline cata-bagulho column (may be empty; main lookup done in worker)
        if catab_dias:
            out["catabagulho_inline"] = {
                "dias":    sorted(catab_dias),
                "horario": catab_horarios[0] if catab_horarios else "",
            }

    except Exception as e:
        out["_erro"] = f"erro extraindo tabela: {e}"

    return out




def inferir_concessionaria(subprefeitura: str) -> str:
    """Mapeamento oficial: Noroeste = Loga, Sudeste = Ecourbis."""
    if not subprefeitura:
        return ""
    s = subprefeitura.lower().strip()
    loga = {
        "sé", "se", "butantã", "butanta", "casa verde", "freguesia do ó",
        "freguesia do o", "jaçanã/tremembé", "jacana/tremembe", "lapa",
        "mooca", "penha", "perus", "pinheiros", "pirituba/jaraguá",
        "pirituba/jaragua", "santana/tucuruvi", "vila maria/vila guilherme",
    }
    ecourbis = {
        "aricanduva/formosa/carrão", "aricanduva", "campo limpo",
        "capela do socorro", "cidade ademar", "cidade tiradentes",
        "ermelino matarazzo", "guaianases", "ipiranga", "itaim paulista",
        "itaquera", "jabaquara", "m'boi mirim", "mboi mirim", "parelheiros",
        "santo amaro", "são mateus", "sao mateus", "são miguel", "sao miguel",
        "vila mariana", "vila prudente", "sapopemba",
    }
    if s in loga:
        return "Loga"
    if s in ecourbis:
        return "Ecourbis"
    for k in loga:
        if k in s:
            return "Loga"
    for k in ecourbis:
        if k in s:
            return "Ecourbis"
    return ""


async def enriquecer_viacep(cep: str) -> dict[str, str]:
    """Busca bairro/cidade no ViaCEP (chamada extra opcional)."""
    if httpx is None:
        return {}
    try:
        async with httpx.AsyncClient(timeout=10) as cli:
            r = await cli.get(VIACEP_URL.format(cep=cep))
            if r.status_code != 200:
                return {}
            d = r.json()
            if d.get("erro"):
                return {}
            return {
                "bairro":  d.get("bairro", ""),
                "cidade":  d.get("localidade", ""),
                "uf":      d.get("uf", ""),
            }
    except Exception:
        return {}


# ────────────────────────────────────────────────────────────────────────────────
# Formatação de saída
# ────────────────────────────────────────────────────────────────────────────────

def construir_registro_saida(dados: dict[str, Any]) -> dict[str, Any] | None:
    """
    IMPROVED version — replaces the original construir_registro_saida().

    Adds:
    • "rua" field (from logradouro captured during scraping).
    • "catabagulho" field (populated by worker after buscar_catabagulho()).
    """
    if "_erro" in dados:
        return None

    cep_fmt      = formatar_cep(dados.get("cep", ""))        # type: ignore[name-defined]
    subpref      = dados.get("subprefeitura", "") or dados.get("bairro", "")
    logradouro   = dados.get("logradouro", "")
    comum        = dados.get("comum", {})
    reciclavel   = dados.get("reciclavel", {})
    catabagulho  = dados.get("catabagulho", {})              # set by worker

    # Prefer inline column if dedicated lookup returned nothing
    if not catabagulho and dados.get("catabagulho_inline"):
        catabagulho = dados["catabagulho_inline"]

    dados_coleta = {
        "comum": {
            "dias":    comum.get("dias", []),
            "horario": comum.get("horario", ""),
        },
        "reciclavel": {
            "dias":    reciclavel.get("dias", []),
            "horario": reciclavel.get("horario", ""),
        },
    }

    record: dict[str, Any] = {
        "cep":          cep_fmt,
        "bairro":       subpref,
        "rua":          logradouro,
        "dados_coleta": dados_coleta,
    }

    if catabagulho:
        record["catabagulho"] = {
            "dias":    catabagulho.get("dias", []),
            "horario": catabagulho.get("horario", ""),
            "proximo": catabagulho.get("proximo", {}),
        }

    return record

# ────────────────────────────────────────────────────────────────────────────────
# Orquestração
# ────────────────────────────────────────────────────────────────────────────────

async def worker(name: int, fila, browser, resultados: list, args, lock):  # type: ignore[override]
    """
    IMPROVED version — replaces the original worker().

    After the main coleta.prefeitura.sp.gov.br scrape succeeds, calls
    buscar_catabagulho() to fetch the cata-bagulho schedule and stores it
    under dados["catabagulho"] before appending to results.
    """
    ctx  = await browser.new_context()
    page = await ctx.new_page()

    while True:
        try:
            cep = fila.get_nowait()          # type: ignore[name-defined]
        except Exception:
            break

        cep = normalizar_cep(cep)            # type: ignore[name-defined]
        print(f"[w{name}] {cep} → consultando...", flush=True)

        # ── 1. Main coleta portal ─────────────────────────────────────────
        try:
            dados = await consultar_cep(page, cep, args.timeout)  # type: ignore[name-defined]
        except Exception as e:
            dados = {"_erro": f"exceção: {e!r}", "cep": cep}

        if dados is None:
            dados = {"_erro": "sem dados", "cep": cep}

        # ── 2. ViaCEP enrichment (optional) ──────────────────────────────
        if args.enriquecer_viacep and "_erro" not in dados:
            extra = await enriquecer_viacep(cep)             # type: ignore[name-defined]
            # Only fill missing fields — don't overwrite scraper data
            for k, v in extra.items():
                if not dados.get(k):
                    dados[k] = v

        # ── 3. Cata-Bagulho lookup ────────────────────────────────────────
        if "_erro" not in dados:
            subpref = dados.get("subprefeitura", "") or dados.get("bairro", "")
            if subpref:
                print(f"[w{name}] {cep} → catabagulho ({subpref})...", flush=True)
                try:
                    catab = await buscar_catabagulho(
                        browser, cep, subpref, timeout=args.timeout
                    )
                    if catab:
                        dados["catabagulho"] = catab
                except Exception as e:
                    print(f"[w{name}] {cep} catabagulho erro: {e!r}", flush=True)

        # ── 4. Metadata ───────────────────────────────────────────────────
        from datetime import datetime, timezone, timedelta          # local import OK
        TZ_SP = timezone(timedelta(hours=-3))
        dados["fonte_url"]   = URL_PORTAL                          # type: ignore[name-defined]
        dados["coletado_em"] = datetime.now(TZ_SP).isoformat(timespec="seconds")

        async with lock:
            resultados.append(dados)

        status = "OK" if "_erro" not in dados else f"ERRO: {dados['_erro']}"
        print(f"[w{name}] {cep} → {status}", flush=True)
        fila.task_done()

    await ctx.close()


async def rodar(args):
    # ── Monta lista de CEPs ─────────────────────────────────────────────────
    ceps: list[str] = []
    if args.amostra:
        ceps.extend(AMOSTRA_CEPS)
    if args.ceps:
        ceps.extend(Path(args.ceps).read_text(encoding="utf-8").splitlines())
    if args.cep:
        ceps.extend(args.cep)
    ceps = [normalizar_cep(c) for c in ceps if c.strip()]
    ceps = list(dict.fromkeys(ceps))  # dedup mantendo ordem

    if not ceps:
        sys.exit("Nenhum CEP fornecido. Use --ceps, --cep ou --amostra.")

    print(f"→ {len(ceps)} CEPs únicos para processar")
    print(f"→ concorrência: {args.concorrencia}, timeout: {args.timeout}s, headless: {args.headless}")

    fila: asyncio.Queue = asyncio.Queue()
    for c in ceps:
        fila.put_nowait(c)

    lock = asyncio.Lock()
    resultados_brutos: list[dict] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=args.headless)
        tasks = [
            asyncio.create_task(
                worker(i + 1, fila, browser, resultados_brutos, args, lock)
            )
            for i in range(args.concorrencia)
        ]
        await asyncio.gather(*tasks)
        await browser.close()

    # ── Formatar registros ──────────────────────────────────────────────────
    registros_finais = [
        r for raw in resultados_brutos
        if (r := construir_registro_saida(raw)) is not None
    ]

    erros = [raw for raw in resultados_brutos if "_erro" in raw]
    if erros:
        print(f"\n⚠  {len(erros)} CEP(s) com erro (ignorados na saída):")
        for e in erros:
            print(f"   {e.get('cep', '?')} → {e['_erro']}")

    # ── Salvar arquivos ─────────────────────────────────────────────────────
    base = Path(args.out).with_suffix("")
    salvar_json(registros_finais, str(base.with_suffix(".json")))
    if args.csv:
        salvar_csv(registros_finais, str(base.with_suffix(".csv")))

    print(f"\n✓ Pronto. {len(registros_finais)} registros salvos.")


# ────────────────────────────────────────────────────────────────────────────────
# Entry-point
# ────────────────────────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(
        description="Scraper de horários de coleta de lixo de SP → JSON / CSV",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--ceps",  help="arquivo .txt com um CEP por linha")
    p.add_argument("--cep",   action="append", default=[], help="CEP individual (pode repetir)")
    p.add_argument("--amostra", action="store_true", help="usa lista interna de ~16 CEPs variados")
    p.add_argument("--out",   default="coletas.json", help="arquivo .json de saída (padrão: coletas.json)")
    p.add_argument("--csv",   action="store_true",    help="também salva um .csv compatível com Excel")
    p.add_argument("--concorrencia", type=int, default=3, help="workers paralelos (padrão 3)")
    p.add_argument("--timeout",      type=float, default=30, help="timeout por consulta (s)")
    p.add_argument(
        "--headless",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="rodar sem janela (padrão sim; use --no-headless p/ debug visual)",
    )
    p.add_argument(
        "--enriquecer-viacep",
        action="store_true",
        help="acrescenta bairro/cidade do ViaCEP em cada registro",
    )
    args = p.parse_args()
    asyncio.run(rodar(args))


if __name__ == "__main__":
    main()
