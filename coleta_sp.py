"""
coleta_sp.py — Scraper e transformador de dados de coleta de lixo de São Paulo.

Coleta dias e horários de coleta domiciliar (comum) e seletiva (reciclável)
do site oficial da Prefeitura de São Paulo (coleta.prefeitura.sp.gov.br),
para uma lista de CEPs, e gera um arquivo JSON Lines (.jsonl).

USO BÁSICO
----------
    # 1. Instalar dependências (uma única vez):
    pip install playwright httpx
    playwright install chromium

    # 2. Rodar:
    python coleta_sp.py --ceps ceps.txt --out coletas.jsonl

    # ou passar CEPs direto na linha de comando:
    python coleta_sp.py --cep 01006000 --cep 04094050 --out coletas.jsonl

    # ou usar a lista de CEPs de amostra embutida (centro/zonas variadas):
    python coleta_sp.py --amostra --out coletas.jsonl

OPÇÕES PRINCIPAIS
-----------------
    --ceps ARQUIVO      Lê CEPs (um por linha) de um arquivo .txt
    --cep CEP           Adiciona um CEP individual (pode repetir)
    --amostra           Usa lista interna de ~40 CEPs cobrindo regiões variadas
    --out ARQUIVO       Caminho do .jsonl de saída (padrão: coletas.jsonl)
    --concorrencia N    Quantos CEPs em paralelo (padrão: 3)
    --headless          Rodar sem janela (padrão: ligado; use --no-headless p/ debugar)
    --timeout S         Timeout por consulta em segundos (padrão: 30)
    --enriquecer-viacep Inclui bairro/cidade vindos do ViaCEP (chamada extra)

FORMATO DE SAÍDA (.jsonl — um JSON por linha)
---------------------------------------------
    {
      "cep": "01006000",
      "logradouro": "Rua Líbero Badaró",
      "subprefeitura": "Sé",
      "concessionaria": "Loga",
      "comum":      {"dias": [1,2,3,4,5,6], "horario": "22:40 - 01:30", "periodo": "Noturno"},
      "reciclavel": {"dias": [5],           "horario": "09:30",         "periodo": "Diurno"},
      "fonte_url": "https://coleta.prefeitura.sp.gov.br/",
      "coletado_em": "2026-05-18T14:32:11-03:00"
    }

NOTAS IMPORTANTES
-----------------
- O endereço de São Paulo costuma ter MAIS DE UM TRECHO por CEP, com horários
  diferentes. Este scraper pega o PRIMEIRO trecho retornado. Para granularidade
  total por trecho, ver o TODO em `extrair_resultados()`.
- Se o site da prefeitura mudar o HTML, ajuste os seletores na função `consultar_cep()`.
- Mapeamento de dias: 1=Segunda, 2=Terça, 3=Quarta, 4=Quinta, 5=Sexta, 6=Sábado, 7=Domingo.

DEPENDÊNCIAS
------------
    playwright >= 1.40
    httpx       >= 0.25   (apenas para --enriquecer-viacep)
"""

from __future__ import annotations

import argparse
import asyncio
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

# httpx é opcional (só pra --enriquecer-viacep)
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

# Mapeamento canônico de dias da semana → número (segunda=1 ... domingo=7).
# Inclui variações com/sem acento, abreviações usadas pelo site da prefeitura
# (que costuma exibir "Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo").
DIA_PARA_NUM: dict[str, int] = {
    "segunda": 1, "segunda-feira": 1, "seg": 1, "2a": 1, "2ª": 1,
    "terca": 2, "terça": 2, "terca-feira": 2, "terça-feira": 2, "ter": 2, "3a": 2, "3ª": 2,
    "quarta": 3, "quarta-feira": 3, "qua": 3, "4a": 3, "4ª": 3,
    "quinta": 4, "quinta-feira": 4, "qui": 4, "5a": 4, "5ª": 4,
    "sexta": 5, "sexta-feira": 5, "sex": 5, "6a": 5, "6ª": 5,
    "sabado": 6, "sábado": 6, "sab": 6, "sáb": 6,
    "domingo": 7, "dom": 7,
}

# CEPs de amostra cobrindo subprefeituras variadas (centro, zonas, ambas concessionárias).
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
# Parsers — a parte crítica e mais propensa a falhar com dados sujos
# ────────────────────────────────────────────────────────────────────────────────

def normalizar_cep(cep: str) -> str:
    """Retorna 8 dígitos. Aceita '01006-000', '01006000', ' 1006000 '."""
    apenas_num = re.sub(r"\D", "", cep)
    return apenas_num.zfill(8)


def parse_dias(texto: str) -> list[int]:
    """
    Converte uma string em português para lista ordenada de dias (1=Seg...7=Dom).

    Cobre os formatos vistos em produção:
        "Segunda, Quarta e Sexta"           → [1, 3, 5]
        "Segunda a Sexta"                    → [1, 2, 3, 4, 5]
        "Segunda à Sexta-feira"              → [1, 2, 3, 4, 5]
        "Diariamente exceto domingo"         → [1, 2, 3, 4, 5, 6]
        "Diariamente"                         → [1, 2, 3, 4, 5, 6, 7]
        "Seg/Qua/Sex"                        → [1, 3, 5]
        ""                                    → []
    """
    if not texto:
        return []
    t = texto.lower().strip()
    t = re.sub(r"\s+", " ", t)

    # casos "diariamente" / "todos os dias"
    if "diariament" in t or "todos os dias" in t:
        excluidos: set[int] = set()
        m = re.search(r"exceto\s+([a-zçáéíóúãâê\- ,]+)", t)
        if m:
            for token in re.split(r"[,\s]+|\be\b", m.group(1)):
                token = token.strip().rstrip(".")
                if token in DIA_PARA_NUM:
                    excluidos.add(DIA_PARA_NUM[token])
        return [d for d in range(1, 8) if d not in excluidos]

    # casos "X a Y" / "X à Y" / "de X a Y"
    m_range = re.search(
        r"(?:de\s+)?([a-zçáéíóúãâê\-]+)\s+(?:a|à|até)\s+([a-zçáéíóúãâê\-]+)", t
    )
    if m_range:
        ini, fim = m_range.group(1), m_range.group(2)
        if ini in DIA_PARA_NUM and fim in DIA_PARA_NUM:
            a, b = DIA_PARA_NUM[ini], DIA_PARA_NUM[fim]
            if a <= b:
                return list(range(a, b + 1))

    # casos enumerados — quebra por vírgula, "e", barra, ponto-e-vírgula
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

    Exemplos:
        "22:40 às 01:30"      → "22:40 - 01:30"
        "das 9h30 às 11h"     → "09:30 - 11:00"
        "9h às 17h"           → "09:00 - 17:00"
        "09:30"               → "09:30"
        "Noturno"             → "" (texto descritivo, não horário)
        ""                    → ""
    """
    if not texto:
        return ""
    t = texto.strip()

    # extrai todas as ocorrências de hora — aceita "9h", "9h30", "09:30", "9:30"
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
    """
    Faz UMA consulta no portal e retorna o dict com dados crus extraídos.

    Estratégia: clica como um humano. Não depende de endpoint XHR interno
    (que pode mudar) e funciona mesmo que a prefeitura troque a stack.
    """
    cep = normalizar_cep(cep)

    # Reabre a home pra cada consulta — o site mantém estado e às vezes não atualiza
    await page.goto(URL_PORTAL, wait_until="domcontentloaded", timeout=int(timeout * 1000))
    await aceitar_cookies(page)

    # Localiza o input do CEP. O DOM real tem um input visível na seção "Coleta de
    # lixo comum e de recicláveis". Tentamos vários seletores em ordem de robustez.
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

    # Botão "Consultar"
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
        # Fallback: pressiona Enter no input
        await cep_input.press("Enter")

    # Espera os resultados aparecerem. O site escreve "Logradouro: <rua>" na resposta.
    try:
        await page.wait_for_function(
            """() => {
                const txt = document.body.innerText;
                return /Logradouro:\\s*\\S+/i.test(txt) || /CEP não encontrado/i.test(txt) || /Nenhum resultado/i.test(txt);
            }""",
            timeout=int(timeout * 1000),
        )
    except PWTimeout:
        return {"_erro": "timeout esperando resultado", "cep": cep}

    body_text = await page.locator("body").inner_text()
    if re.search(r"CEP n[ãa]o encontrado|Nenhum resultado", body_text, re.I):
        return {"_erro": "cep não encontrado no portal", "cep": cep}

    return await extrair_resultados(page, body_text, cep)


async def extrair_resultados(page: Page, body_text: str, cep: str) -> dict[str, Any]:
    """
    Extrai logradouro, subprefeitura, e tabela de dias × (Domiciliar | Seletiva).

    A tabela tem colunas: Dia | Domiciliar | Seletiva
    Linhas: Período | Segunda | Terça | ... | Domingo
    A linha "Período" indica Diurno/Noturno para cada serviço.
    Em cada célula dia×serviço, vem o horário (ou vazio se não há coleta).

    TODO (melhoria de granularidade): o portal lista MÚLTIPLOS TRECHOS para um
    CEP quando ele cobre várias quadras. Hoje pegamos o primeiro trecho exibido.
    Para varrer todos, iterar nos itens de uma `<select>` ou `<ul>` de trechos
    e fazer click() em cada um. Veja o método consultar_cep() para o ponto certo
    de inserção do loop.
    """
    out: dict[str, Any] = {"cep": cep}

    # Logradouro / Subprefeitura — vêm no formato "Logradouro: <rua>"
    for chave, label in [("logradouro", "Logradouro:"), ("subprefeitura", "Subprefeitura:")]:
        m = re.search(rf"{re.escape(label)}\s*(.+)", body_text)
        if m:
            valor = m.group(1).split("\n")[0].strip()
            out[chave] = valor

    # Inferir concessionária — Loga (Norte/Oeste/Centro/parte Leste) vs Ecourbis (Sul/parte Leste)
    out["concessionaria"] = inferir_concessionaria(out.get("subprefeitura", ""))

    # Tabela de coleta — extrai linha por linha
    try:
        # Pega a primeira tabela que tem "Domiciliar" e "Seletiva" no header
        tabelas = page.locator("table")
        n_tabelas = await tabelas.count()
        tabela_alvo = None
        for i in range(n_tabelas):
            t = tabelas.nth(i)
            try:
                cab = (await t.inner_text()).lower()
                if "domiciliar" in cab and ("seletiva" in cab or "reciclável" in cab):
                    tabela_alvo = t
                    break
            except Exception:
                continue

        if tabela_alvo is None:
            out["_erro"] = "tabela de horários não encontrada"
            return out

        linhas = tabela_alvo.locator("tr")
        n_linhas = await linhas.count()

        periodo_comum = ""
        periodo_reciclavel = ""
        dias_comum: list[int] = []
        dias_reciclavel: list[int] = []
        horarios_comum: list[str] = []
        horarios_reciclavel: list[str] = []

        for i in range(n_linhas):
            celulas_txt = []
            celulas = linhas.nth(i).locator("th, td")
            n_c = await celulas.count()
            for j in range(n_c):
                celulas_txt.append((await celulas.nth(j).inner_text()).strip())

            if len(celulas_txt) < 3:
                continue

            rotulo = celulas_txt[0].lower().strip().rstrip(":")
            col_comum = celulas_txt[1].strip()
            col_recic = celulas_txt[2].strip()

            if "período" in rotulo or "periodo" in rotulo:
                periodo_comum = col_comum
                periodo_reciclavel = col_recic
                continue
            if rotulo in DIA_PARA_NUM:
                dia_num = DIA_PARA_NUM[rotulo]
                if col_comum:
                    dias_comum.append(dia_num)
                    h = parse_horario(col_comum)
                    if h and h not in horarios_comum:
                        horarios_comum.append(h)
                if col_recic:
                    dias_reciclavel.append(dia_num)
                    h = parse_horario(col_recic)
                    if h and h not in horarios_reciclavel:
                        horarios_reciclavel.append(h)

        out["comum"] = {
            "dias": sorted(set(dias_comum)),
            "horario": horarios_comum[0] if horarios_comum else "",
            "periodo": periodo_comum,
        }
        out["reciclavel"] = {
            "dias": sorted(set(dias_reciclavel)),
            "horario": horarios_reciclavel[0] if horarios_reciclavel else "",
            "periodo": periodo_reciclavel,
        }
    except Exception as e:
        out["_erro"] = f"erro extraindo tabela: {e}"

    return out


def inferir_concessionaria(subprefeitura: str) -> str:
    """Mapeamento oficial: agrupamento Noroeste = Loga, Sudeste = Ecourbis."""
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
    # Match parcial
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
                "bairro": d.get("bairro", ""),
                "cidade": d.get("localidade", ""),
                "uf": d.get("uf", ""),
            }
    except Exception:
        return {}


# ────────────────────────────────────────────────────────────────────────────────
# Orquestração
# ────────────────────────────────────────────────────────────────────────────────

async def worker(name: int, fila: asyncio.Queue, browser, out_file, args, lock):
    ctx = await browser.new_context()
    page = await ctx.new_page()
    while True:
        try:
            cep = fila.get_nowait()
        except asyncio.QueueEmpty:
            break

        cep = normalizar_cep(cep)
        print(f"[w{name}] {cep} → consultando...", flush=True)
        try:
            dados = await consultar_cep(page, cep, args.timeout)
        except Exception as e:
            dados = {"_erro": f"exceção: {e!r}", "cep": cep}

        if dados is None:
            dados = {"_erro": "sem dados", "cep": cep}

        if args.enriquecer_viacep and "_erro" not in dados:
            extra = await enriquecer_viacep(cep)
            dados.update(extra)

        dados["fonte_url"] = URL_PORTAL
        dados["coletado_em"] = datetime.now(TZ_SP).isoformat(timespec="seconds")

        linha = json.dumps(dados, ensure_ascii=False)
        async with lock:
            out_file.write(linha + "\n")
            out_file.flush()

        status = "OK" if "_erro" not in dados else f"ERRO: {dados['_erro']}"
        print(f"[w{name}] {cep} → {status}", flush=True)
        fila.task_done()
    await ctx.close()


async def rodar(args):
    # monta lista final de CEPs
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
    print(f"→ saída: {args.out}")
    print(f"→ concorrência: {args.concorrencia}, timeout: {args.timeout}s, headless: {args.headless}")

    fila: asyncio.Queue = asyncio.Queue()
    for c in ceps:
        fila.put_nowait(c)

    lock = asyncio.Lock()
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as out_file:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=args.headless)
            tasks = [
                asyncio.create_task(worker(i + 1, fila, browser, out_file, args, lock))
                for i in range(args.concorrencia)
            ]
            await asyncio.gather(*tasks)
            await browser.close()

    print(f"\n✓ Pronto. Linhas escritas em {args.out}")


def main():
    p = argparse.ArgumentParser(
        description="Scraper de horários de coleta de lixo de SP → JSONL",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--ceps", help="arquivo .txt com um CEP por linha")
    p.add_argument("--cep", action="append", default=[], help="CEP individual (pode repetir)")
    p.add_argument("--amostra", action="store_true", help="usa lista interna de ~16 CEPs variados")
    p.add_argument("--out", default="coletas.jsonl", help="arquivo .jsonl de saída")
    p.add_argument("--concorrencia", type=int, default=3, help="workers paralelos (padrão 3)")
    p.add_argument("--timeout", type=float, default=30, help="timeout por consulta (s)")
    p.add_argument("--headless", action=argparse.BooleanOptionalAction, default=True,
                   help="rodar sem janela (padrão sim; use --no-headless p/ debug visual)")
    p.add_argument("--enriquecer-viacep", action="store_true",
                   help="acrescenta bairro/cidade do ViaCEP em cada registro")
    args = p.parse_args()

    asyncio.run(rodar(args))


if __name__ == "__main__":
    main()
