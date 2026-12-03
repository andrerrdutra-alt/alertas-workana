"""
Bot de alertas do Workana -> Telegram (Filhos da Natureza / André Dutra)

O que faz, a cada execução:
1. Abre a busca filtrada do Workana (URL_BUSCA).
2. Lê os projetos da página (título, link, orçamento, trecho da descrição).
3. Filtra pelas palavras-chave e pelas palavras a ignorar.
4. Manda no Telegram só os projetos que ainda não foram enviados.
5. Guarda os já vistos em vistos.json (para não repetir).

O TOKEN do bot e o CHAT_ID ficam nos "Secrets" do GitHub, nunca no código.
"""

import html
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ======================= CONFIGURAÇÃO (pode editar) =======================

URL_BUSCA = (
    "https://www.workana.com/jobs?language=en%2Cpt&publication=1d"
    "&skills=facebook-ads%2Cgoogle-adwords%2Cadvertising-on-google-facebook-1"
    "%2Cinternet-marketing%2Clead-generation"
)

# Gera alerta se o título OU a descrição tiver QUALQUER uma destas expressões
PALAVRAS_ALERTA = [
    "tráfego pago", "meta ads", "facebook ads", "google ads", "mídia paga",
    "gestor de tráfego", "geração de leads", "marketing digital",
    "especialista em tráfego", "mídia digital", "gerar leads", "campanha paga",
    "estratégia online", "estratégia de marketing digital", "digital marketing",
    "pay media", "otimização de campanhas", "plano de mídia",
]

# Ignora o projeto se tiver QUALQUER uma destas
PALAVRAS_IGNORAR = ["estágio", "voluntário", "sem remuneração"]

# Arquivo onde ficam os projetos já enviados
ARQUIVO_VISTOS = Path("vistos.json")

# ==========================================================================

CABECALHOS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}


def normalizar(texto: str) -> str:
    """Minúsculas e sem acentos, para comparar 'tráfego' com 'trafego'."""
    texto = unicodedata.normalize("NFKD", texto or "")
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", texto.lower()).strip()


ALERTA_N = [normalizar(p) for p in PALAVRAS_ALERTA]
IGNORAR_N = [normalizar(p) for p in PALAVRAS_IGNORAR]


def passa_no_filtro(projeto: dict) -> bool:
    texto = normalizar(projeto["titulo"] + " " + projeto.get("descricao", ""))
    if any(p in texto for p in IGNORAR_N):
        return False
    return any(p in texto for p in ALERTA_N)


def baixar_pagina() -> str:
    r = requests.get(URL_BUSCA, headers=CABECALHOS, timeout=30)
    r.raise_for_status()
    return r.text


def _id_do_link(link: str) -> str:
    m = re.search(r"/job/([^/?#]+)", link)
    return m.group(1) if m else link


def _ler_json_embutido(soup: BeautifulSoup) -> list:
    """Tenta ler a lista de projetos que o Workana às vezes embute em JSON."""
    projetos = []
    for tag in soup.find_all(True):
        for nome, valor in tag.attrs.items():
            if not isinstance(valor, str) or "{" not in valor or "slug" not in valor:
                continue
            try:
                dados = json.loads(html.unescape(valor))
            except (ValueError, TypeError):
                continue
            pilha = [dados]
            while pilha:
                item = pilha.pop()
                if isinstance(item, dict):
                    if "slug" in item and ("title" in item or "name" in item):
                        titulo = BeautifulSoup(str(item.get("title") or item.get("name")), "html.parser").get_text(" ", strip=True)
                        slug = str(item["slug"])
                        desc = BeautifulSoup(str(item.get("description", "")), "html.parser").get_text(" ", strip=True)
                        orc = item.get("budget") or item.get("budgetFormatted") or ""
                        if isinstance(orc, dict):
                            orc = orc.get("formatted") or orc.get("text") or ""
                        projetos.append({
                            "id": slug,
                            "titulo": titulo,
                            "link": f"https://www.workana.com/job/{slug}",
                            "descricao": desc[:600],
                            "orcamento": BeautifulSoup(str(orc), "html.parser").get_text(" ", strip=True),
                        })
                    pilha.extend(item.values())
                elif isinstance(item, list):
                    pilha.extend(item)
    return projetos


def _ler_html(soup: BeautifulSoup) -> list:
    """Plano B: procura os links /job/... e o texto do cartão de cada projeto."""
    projetos, vistos = [], set()
    for a in soup.select('a[href*="/job/"]'):
        link = a.get("href", "")
        if link.startswith("/"):
            link = "https://www.workana.com" + link
        pid = _id_do_link(link)
        titulo = a.get_text(" ", strip=True)
        if not titulo or pid in vistos:
            continue
        vistos.add(pid)
        # Sobe até o maior bloco que contém só ESTE projeto (o "cartão")
        cartao = a
        while cartao.parent is not None and cartao.parent.name not in ("body", "html", "[document]"):
            ids_no_pai = {_id_do_link(x.get("href", "")) for x in cartao.parent.select('a[href*="/job/"]')}
            if len(ids_no_pai) > 1:
                break
            cartao = cartao.parent
        texto = cartao.get_text(" ", strip=True)
        m = re.search(r"((?:Menos de |Mais de )?(?:R\$|USD|US\$)\s?[\d\.,]+(?:\s?-\s?(?:R\$|USD|US\$)?\s?[\d\.,]+)?)", texto)
        projetos.append({
            "id": pid,
            "titulo": titulo,
            "link": link.split("?")[0],
            "descricao": texto[:600],
            "orcamento": m.group(1) if m else "",
        })
    return projetos


def ler_projetos(pagina: str) -> list:
    soup = BeautifulSoup(pagina, "html.parser")
    # Junta as duas leituras; a do JSON (mais completa) tem prioridade
    unicos = {}
    for p in _ler_json_embutido(soup) + _ler_html(soup):
        unicos.setdefault(p["id"], p)
    return list(unicos.values())


def enviar_telegram(texto: str) -> None:
    token = os.environ["TELEGRAM_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": texto, "parse_mode": "HTML",
              "disable_web_page_preview": True},
        timeout=30,
    )
    r.raise_for_status()


def montar_mensagem(p: dict) -> str:
    e = html.escape
    linhas = ["🔔 <b>Novo projeto no Workana</b>", "", f"<b>{e(p['titulo'])}</b>"]
    if p.get("orcamento"):
        linhas.append(f"💰 {e(p['orcamento'])}")
    linhas += ["", f"👉 {e(p['link'])}"]
    return "\n".join(linhas)


def carregar_vistos() -> dict:
    if ARQUIVO_VISTOS.exists():
        return json.loads(ARQUIVO_VISTOS.read_text(encoding="utf-8"))
    return {"primeira_execucao_feita": False, "ids": [], "aviso_erro_enviado": False}


def salvar_vistos(estado: dict) -> None:
    estado["ids"] = estado["ids"][-1000:]  # guarda só os últimos 1000
    ARQUIVO_VISTOS.write_text(json.dumps(estado, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> None:
    if "--teste" in sys.argv:
        enviar_telegram("✅ Bot de alertas do Workana conectado! Os novos projetos vão chegar aqui.")
        print("Mensagem de teste enviada.")
        return

    estado = carregar_vistos()
    try:
        projetos = ler_projetos(baixar_pagina())
    except requests.RequestException as erro:
        print(f"Erro ao abrir o Workana: {erro}")
        if not estado.get("aviso_erro_enviado"):
            enviar_telegram(f"⚠️ O bot não conseguiu abrir o Workana ({html.escape(str(erro))[:200]}). "
                            "Vou continuar tentando; se repetir por muito tempo, avise o Claude.")
            estado["aviso_erro_enviado"] = True
            salvar_vistos(estado)
        return

    print(f"Projetos lidos na página: {len(projetos)}")
    if not projetos and not estado.get("aviso_erro_enviado"):
        enviar_telegram("⚠️ O bot abriu o Workana, mas não encontrou nenhum projeto na página. "
                        "Pode ser só falta de projetos novos ou mudança no site.")
        estado["aviso_erro_enviado"] = True
    elif projetos:
        estado["aviso_erro_enviado"] = False

    ja_vistos = set(estado["ids"])
    novos = [p for p in projetos if p["id"] not in ja_vistos]

    if not estado.get("primeira_execucao_feita"):
        # Na 1ª vez só registra o que já existe, para não lotar o Telegram
        estado["ids"].extend(p["id"] for p in novos)
        estado["primeira_execucao_feita"] = True
        salvar_vistos(estado)
        filtrados = [p for p in projetos if passa_no_filtro(p)]
        enviar_telegram(f"✅ Bot ativo. Encontrei {len(projetos)} projetos na busca agora "
                        f"({len(filtrados)} batem com suas palavras-chave). "
                        "A partir de agora te aviso só dos NOVOS.")
        return

    enviados = 0
    for p in novos:
        estado["ids"].append(p["id"])
        if passa_no_filtro(p):
            enviar_telegram(montar_mensagem(p))
            enviados += 1
    salvar_vistos(estado)
    print(f"Novos: {len(novos)} | Enviados ao Telegram: {enviados}")


if __name__ == "__main__":
    main()
