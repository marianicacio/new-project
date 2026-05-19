"""
coleta_sp_patch.py — Versão corrigida com suporte a datas de Cata-Bagulho e filtragem rígida de dias de coleta comum.
"""

from __future__ import annotations
import re
from datetime import datetime, timezone, timedelta
from typing import Any

# ════════════════════════════════════════════════════════════════════════════════
# CONSTANT — Catabagulho per-subprefeitura lookup URLs
# ════════════════════════════════════════════════════════════════════════════════
CATABAGULHO_URL_MAP: dict[str, str] = {
    "se":                        "https://sustentare.saclimpeza2.com.br/mapa/",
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
    "casa verde":                "https://limpebrassp.saclimpeza2.com.br/mapa/",
    "freguesia/brasilandia":     "https://spurbano.saclimpeza2.com.br/mapa/",
    "freguesia do o":            "https://spurbano.saclimpeza2.com.br/mapa/",
    "jacana/tremembe":           "https://limpebrassp.saclimpeza2.com.br/mapa/",
    "perus":                     "https://spurbano.saclimpeza2.com.br/mapa/",
    "pirituba/jaragua":          "https://spurbano.saclimpeza2.com.br/mapa/",
    "santana/tucuruvi":          "https://limpebrassp.saclimpeza2.com.br/mapa/",
    "vila maria/vila guilherme": "https://limpebrassp.saclimpeza2.com.br/mapa/",
    "butanta":                   "https://constroeste.saclimpeza2.com.br/mapa/",
    "lapa":                      "https://ecossambiental.saclimpeza2.com.br/mapa/",
    "pinheiros":                 "https://ecossambiental.saclimpeza2.com.br/mapa/",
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
# NEW FUNCTION — Catabagulho lookup via Playwright (CORRIGIDO PARA DATAS PRÓXIMAS)
# ════════════════════════════════════════════════════════════════════════════════
async def buscar_catabagulho(
    browser,
    cep: str,
    subprefeitura: str,
    timeout: float = 30,
) -> dict[str, Any]:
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
        await page.wait_for_timeout(1500)

        for sel in ['button:has-text("Aceitar")', 'button:has-text("OK")', 'button:has-text("Concordo")']:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=1000):
                    await btn.click()
                    await page.wait_for_timeout(400)
                    break
            except Exception:
                pass

        input_selectors = [
            'input[placeholder*="CEP" i]',
            'input[placeholder*="endere" i]',
            'input[placeholder*="rua" i]',
            'input[type="text"]',
            'input[type="search"]',
        ]
        inp = None
        for sel in input_selectors:
            try:
                loc = page.locator(sel).first
                await loc.wait_for(state="visible", timeout=2000)
                inp = loc
                break
            except Exception:
                continue

        if inp is None:
            return {}

        for query in [cep, cep[:5]]:
            await inp.triple_click()
            await inp.fill(query)
            await inp.press("Enter")

            try:
                await page.wait_for_function(
                    """() => {
                        const t = document.body.innerText.toLowerCase();
                        return t.includes('bagulho') || t.includes('volumoso')
                            || t.includes('não encontrado') || t.includes('nao encontrado')
                            || t.includes('sem resultado');
                    }""",
                    timeout=int(min(timeout, 15) * 1000),
                )
            except Exception:
                pass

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
    Escaneia o texto buscando datas específicas de Cata-Bagulho.
    Identifica a data futura mais próxima.
    """
    datas_str = re.findall(r'\b(\d{2}/\d{2}/\d{2,4})\b', body_text)
    hoje = datetime.now()
    datas_validas = []

    for d_str in datas_str:
        try:
            fmt = "%d/%m/%Y" if len(d_str.split('/')[-1]) == 4 else "%d/%m/%y"
            dt = datetime.strptime(d_str, fmt)
            if (dt - hoje).days >= -1:
                datas_validas.append(dt)
        except ValueError:
            continue

    horario = ""
    m_horario = re.search(r'(\d{1,2}[:h]\d{0,2}\s*(?:às|-|a)\s*\d{1,2}[:h]\d{0,2})', body_text, re.IGNORECASE)
    if m_horario:
        horario = m_horario.group(1)

    if datas_validas:
        datas_validas.sort()
        proxima_data = datas_validas[0]
        return {
            "proxima_data": proxima_data.strftime("%d/%m/%Y"),
            "dias": [],
            "horario": horario,
            "tipo": "data_exata"
        }

    lines = body_text.splitlines()
    for i, line in enumerate(lines):
        low = line.lower()
        if "bagulho" not in low and "volumoso" not in low:
            continue

        bloco = " ".join(lines[i : i + 3])
        dias = parse_dias(bloco)        # type: ignore[name-defined]
        horario_fb = parse_horario(bloco) or horario # type: ignore[name-defined]

        if dias:
            return {
                "dias": sorted(dias),
                "horario": horario_fb,
                "tipo": "dia_semana"
            }

    return {}

# ════════════════════════════════════════════════════════════════════════════════
# REPLACEMENT — extrair_resultados()
# ════════════════════════════════════════════════════════════════════════════════
async def extrair_resultados(page, body_text: str, cep: str) -> dict[str, Any]:
    out: dict[str, Any] = {"cep": cep}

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

        linhas = tabela_alvo.locator("tr")
        n_linhas = await linhas.count()

        idx_comum    = 1
        idx_reciclavel = 2
        idx_catab    = None

        for i in range(min(3, n_linhas)):
            celulas = linhas.nth(i).locator("th, td")
            n_c = await celulas.count()
            ths = linhas.nth(i).locator("th")
            n_th = await ths.count()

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
            break

        periodo_comum      = ""
        periodo_reciclavel = ""
        dias_comum: list[int]          = []
        dias_reciclavel: list[int]     = []
        horarios_comum: list[str]      = []
        horarios_reciclavel: list[str] = []
        catab_dias: list[int]          = []
        catab_horarios: list[str]      = []

        def texto_indica_coleta(txt: str) -> bool:
            t = txt.strip().lower()
            if not t or t in ["-", "não", "nao", "não há", "n/a", "não há coleta", "x"]:
                return False
            if re.fullmatch(r'[\-\s_]+', t):
                return False
            return True

        for i in range(n_linhas):
            celulas = linhas.nth(i).locator("th, td")
            n_c = await celulas.count()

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

            if re.search(r"per[ií]odo", rotulo):
                periodo_comum      = col_comum
                periodo_reciclavel = col_recic
                continue

            ths_row = linhas.nth(i).locator("th")
            n_th_row = await ths_row.count()
            if n_th_row == n_c:
                continue

            rotulo_norm = (
                rotulo
                .replace("ç","c").replace("á","a").replace("â","a")
                .replace("ã","a").replace("é","e").replace("ê","e")
                .replace("í","i").replace("ó","o").replace("ô","o")
                .replace("ú","u").replace("ü","u")
            )
            rotulo_short = rotulo_norm.split()[0].rstrip(".")

            dia_num = (
                DIA_PARA_NUM.get(rotulo)        # type: ignore[name-defined]
                or DIA_PARA_NUM.get(rotulo_norm)  # type: ignore[name-defined]
                or DIA_PARA_NUM.get(rotulo_short)  # type: ignore[name-defined]
            )
            if dia_num is None:
                continue

            if texto_indica_coleta(col_comum) and dia_num not in dias_comum:
                dias_comum.append(dia_num)
                h = parse_horario(col_comum)   # type: ignore[name-defined]
                if h and h not in horarios_comum:
                    horarios_comum.append(h)

            if texto_indica_coleta(col_recic) and dia_num not in dias_reciclavel:
                dias_reciclavel.append(dia_num)
                h = parse_horario(col_recic)   # type: ignore[name-defined]
                if h and h not in horarios_reciclavel:
                    horarios_reciclavel.append(h)

            if col_catab and texto_indica_coleta(col_catab) and dia_num not in catab_dias:
                catab_dias.append(dia_num)
                h = parse_horario(col_catab)   # type: ignore[name-defined]
                if h and h not in catab_horarios:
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
    if "_erro" in dados:
        return None

    cep_fmt      = formatar_cep(dados.get("cep", ""))        # type: ignore[name-defined]
    subpref      = dados.get("subprefeitura", "") or dados.get("bairro", "")
    logradouro   = dados.get("logradouro", "")
    comum        = dados.get("comum", {})
    reciclavel   = dados.get("reciclavel", {})
    catabagulho  = dados.get("catabagulho", {})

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
            "proxima_data": catabagulho.get("proxima_data"),
            "dias":         catabagulho.get("dias", []),
            "horario":      catabagulho.get("horario", ""),
        }
        if not record["catabagulho"]["proxima_data"]:
            del record["catabagulho"]["proxima_data"]

    return record

# ════════════════════════════════════════════════════════════════════════════════
# REPLACEMENT — worker()
# ════════════════════════════════════════════════════════════════════════════════
async def worker(name: int, fila, browser, resultados: list, args, lock):
    ctx  = await browser.new_context()
    page = await ctx.new_page()

    while True:
        try:
            cep = fila.get_nowait()          # type: ignore[name-defined]
        except Exception:
            break

        cep = normalizar_cep(cep)            # type: ignore[name-defined]
        print(f"[w{name}] {cep} → consultando...", flush=True)

        try:
            dados = await consultar_cep(page, cep, args.timeout)  # type: ignore[name-defined]
        except Exception as e:
            dados = {"_erro": f"exceção: {e!r}", "cep": cep}

        if dados is None:
            dados = {"_erro": "sem dados", "cep": cep}

        if args.enriquecer_viacep and "_erro" not in dados:
            extra = await enriquecer_viacep(cep)             # type: ignore[name-defined]
            for k, v in extra.items():
                if not dados.get(k):
                    dados[k] = v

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

        TZ_SP = timezone(timedelta(hours=-3))
        dados["fonte_url"]   = URL_PORTAL                                  # type: ignore[name-defined]
        dados["coletado_em"] = datetime.now(TZ_SP).isoformat(timespec="seconds")

        async with lock:
            resultados.append(dados)

        status = "OK" if "_erro" not in dados else f"ERRO: {dados['_erro']}"
        print(f"[w{name}] {cep} → {status}", flush=True)
        fila.task_done()

    await ctx.close()
