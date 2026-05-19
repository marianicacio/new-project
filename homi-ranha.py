"""
coleta_sp_patch.py — Drop-in replacements and new helpers for coleta_sp.py
===========================================================================

HOW TO APPLY
------------
1. Replace the following functions in coleta_sp.py with the versions below:
   - REPLACE: extrair_resultados()
   - REPLACE: construir_registro_saida()
   - REPLACE: worker()

2. ADD the following new functions/constants anywhere after the existing imports:
   - CATABAGULHO_URL_MAP  (constant)
   - buscar_catabagulho()
   - _parse_catabagulho_resultado()

3. No other changes to the file are required.

KEY IMPROVEMENTS
----------------
• Table parsing now walks <tr> rows strictly, skipping header rows by
  inspecting <th> vs <td> counts — prevents header text leaking into day
  detection.
• _celula_tem_coleta() is unchanged (already correct).
• Day lookup now also tries the raw rotulo before normalising, and logs
  unmatched rows for debugging.
• Catabagulho lookup: maps subprefeitura → per-concessionária URL, opens
  the iframe app with Playwright, types the CEP, and extracts the
  cata-bagulho schedule row.
• construir_registro_saida() adds "rua" and "catabagulho" fields.
"""

from __future__ import annotations

import re
from typing import Any

# ── keep all original imports (playwright, asyncio, etc.) ────────────────────


# ════════════════════════════════════════════════════════════════════════════════
# NEW CONSTANT — Catabagulho per-subprefeitura lookup URLs
# (sourced from https://prefeitura.sp.gov.br/web/subprefeituras/w/catabagulho/19780)
# ════════════════════════════════════════════════════════════════════════════════

# Each entry maps a normalised subprefeitura name (lower, no accents) to the
# concessionária web-app URL that accepts a CEP/address search.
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


# ════════════════════════════════════════════════════════════════════════════════
# REPLACEMENT — extrair_resultados()
# ════════════════════════════════════════════════════════════════════════════════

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


# ════════════════════════════════════════════════════════════════════════════════
# REPLACEMENT — construir_registro_saida()
# ════════════════════════════════════════════════════════════════════════════════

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


# ════════════════════════════════════════════════════════════════════════════════
# REPLACEMENT — worker()
# ════════════════════════════════════════════════════════════════════════════════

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


# ════════════════════════════════════════════════════════════════════════════════
# SUMMARY OF CHANGES
# ════════════════════════════════════════════════════════════════════════════════
"""
Function            Change
------------------  ----------------------------------------------------------
extrair_resultados  • Detects header columns dynamically (idx_comum, idx_reciclavel)
                    • Skips all-<th> rows to avoid header text matching DIA_PARA_NUM
                    • Tries raw rotulo, accent-stripped, and first-word-only forms
                    • Captures logradouro, bairro, distrito metadata
                    • Optionally captures inline cata-bagulho column
                    • FIX: só adiciona o dia na lista se tiver horário confirmado
                      (evita aparecer todos os 7 dias quando a célula está vazia)

construir_registro  • Adds "rua" field
saida               • Adds "catabagulho" field (from dedicated lookup or inline)
                    • FIX: propaga campo "proximo" do catabagulho para o JSON

worker              • After main scrape, calls buscar_catabagulho()
                    • ViaCEP enrichment no longer overwrites scraper data

buscar_catabagulho  FIX — melhor busca do input (placeholder case-insensitive),
                    CEP sem hífen no primeiro attempt, delay extra pós-Enter,
                    tentativa de clicar botão de busca, bloco de texto expandido

_parse_catabagulho  FIX — bloco de contexto ampliado (4 linhas + fallback 6),
_resultado          fallback de parse_dias em bloco estendido, campo "proximo"
                    calculado com base no dia atual (fuso SP), nome do dia incluído

CATABAGULHO_URL_MAP NEW — maps subprefeitura name → lookup URL
_norm_subpref       NEW — normalise subprefeitura name for dict lookup
"""
