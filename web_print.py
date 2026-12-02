"""
Captura de página web (print da página inteira) com marca d'água.

O servidor cola o link de um anúncio na tela de avaliação; o sistema abre a página
num navegador sem janela (Playwright + o Microsoft Edge já instalado no Windows,
sem baixar navegador), tira o print da página completa e aplica:
  - uma faixa no topo, acrescentada acima da página, com o link completo e a
    data/hora da captura;
  - uma marca d'água diagonal semitransparente, repetida pela imagem toda, com o
    link e a data/hora.

Configuração (variáveis de ambiente):
  PRINT_URL_BROWSER                 canal do navegador (padrão "msedge"; "chrome" também serve)
  PRINT_URL_PERMITIR_REDE_INTERNA   "1" permite capturar endereços de rede interna
                                    (por padrão só endereços públicos, para que o recurso
                                    não sirva para ler serviços internos pelo servidor)
"""
import io
import ipaddress
import os
import socket
import threading
from datetime import datetime
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont

VIEWPORT_W = 1280
VIEWPORT_H = 900
MAX_H = 12000               # altura máxima capturada (px); páginas maiores são cortadas
GOTO_TIMEOUT_MS = 30000
SETTLE_MS = 1500            # espera para conteúdo carregado de forma assíncrona
JPEG_QUALITY = 80
MAX_CONCURRENT = 2          # capturas simultâneas (cada uma abre um navegador)

BROWSER_CHANNEL = os.environ.get('PRINT_URL_BROWSER', 'msedge')
PERMITIR_REDE_INTERNA = os.environ.get('PRINT_URL_PERMITIR_REDE_INTERNA') == '1'

_slots = threading.BoundedSemaphore(MAX_CONCURRENT)


class PrintError(Exception):
    """Erro com mensagem pronta para o usuário."""


# ── Validação do link ───────────────────────────────────────────────────────

def _ip_bloqueado(ip):
    ip = ipaddress.ip_address(ip)
    if PERMITIR_REDE_INTERNA:
        return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast
    return not ip.is_global


def _host_bloqueado(host, cache=None):
    host = (host or '').strip('[]').lower()
    if cache is not None and host in cache:
        return cache[host]
    if host == 'localhost' or host.endswith('.localhost'):
        bloqueado = True
    else:
        try:
            bloqueado = _ip_bloqueado(host)
        except ValueError:
            try:
                infos = socket.getaddrinfo(host, None)
                bloqueado = any(_ip_bloqueado(i[4][0]) for i in infos)
            except (socket.gaierror, UnicodeError, ValueError):
                # Sem DNS local (rede com proxy): o proxy resolve o nome externo.
                bloqueado = False
    if cache is not None:
        cache[host] = bloqueado
    return bloqueado


def validar_url(url):
    """Normaliza o link (acrescenta https:// se faltar) ou levanta PrintError."""
    url = (url or '').strip()
    if not url:
        raise PrintError('Cole o link da página.')
    if len(url) > 4000:
        raise PrintError('Link longo demais.')
    if '://' not in url:
        url = 'https://' + url
    partes = urlsplit(url)
    if partes.scheme not in ('http', 'https') or not partes.hostname:
        raise PrintError('Link inválido: use um endereço http:// ou https://.')
    if _host_bloqueado(partes.hostname):
        raise PrintError('Este endereço não pode ser capturado (rede interna).')
    return url


# ── Captura ─────────────────────────────────────────────────────────────────

_SCROLL_JS = """
async (maxH) => {
  // Rola a página para disparar imagens com carregamento tardio (lazy loading).
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const step = Math.max(window.innerHeight * 0.8, 400);
  for (let y = 0; y < Math.min(document.documentElement.scrollHeight, maxH); y += step) {
    window.scrollTo(0, y);
    await sleep(120);
  }
  window.scrollTo(0, 0);
  await sleep(300);
  return Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0);
}
"""


def _capturar_png(url):
    try:
        from playwright.sync_api import sync_playwright, Error as PWError, \
            TimeoutError as PWTimeout
    except ImportError:
        raise PrintError('Captura de páginas indisponível no servidor: '
                         'instale o Playwright (pip install playwright).')

    cache_hosts = {}

    def filtro(route):
        host = urlsplit(route.request.url).hostname
        if route.request.url.startswith(('http://', 'https://')) and \
                _host_bloqueado(host, cache_hosts):
            route.abort('blockedbyclient')
        else:
            route.continue_()

    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=True)
            except PWError as e:
                raise PrintError(f'Não foi possível abrir o navegador ({BROWSER_CHANNEL}) '
                                 f'no servidor: {str(e).splitlines()[0]}')
            try:
                # Agente de usuário sem "Headless", para reduzir bloqueios anti-robô
                tmp = browser.new_page()
                ua = tmp.evaluate('navigator.userAgent').replace('Headless', '')
                tmp.close()
                ctx = browser.new_context(
                    viewport={'width': VIEWPORT_W, 'height': VIEWPORT_H},
                    user_agent=ua, locale='pt-BR', timezone_id='America/Sao_Paulo',
                    ignore_https_errors=True,
                )
                page = ctx.new_page()
                page.route('**/*', filtro)
                try:
                    resp = page.goto(url, wait_until='load', timeout=GOTO_TIMEOUT_MS)
                except PWTimeout:
                    resp = None       # página lenta: captura o que já carregou
                except PWError as e:
                    msg = str(e).splitlines()[0]
                    if 'ERR_BLOCKED_BY_CLIENT' in msg:
                        raise PrintError('Este endereço não pode ser capturado (rede interna).')
                    raise PrintError(f'Não foi possível abrir a página: {msg}')
                if resp is not None and resp.status >= 400:
                    raise PrintError(f'A página respondeu com erro HTTP {resp.status}.')
                page.wait_for_timeout(SETTLE_MS)
                try:
                    altura = int(page.evaluate(_SCROLL_JS, MAX_H))
                except PWError:
                    altura = VIEWPORT_H
                altura = max(VIEWPORT_H, min(altura, MAX_H))
                page.wait_for_timeout(500)
                png = page.screenshot(
                    full_page=True, timeout=GOTO_TIMEOUT_MS,
                    clip={'x': 0, 'y': 0, 'width': VIEWPORT_W, 'height': altura},
                )
                return png, page.url
            finally:
                browser.close()
    except PrintError:
        raise
    except PWError as e:
        raise PrintError(f'Falha ao capturar a página: {str(e).splitlines()[0]}')


# ── Marca d'água ────────────────────────────────────────────────────────────

def _fonte(tamanho, negrito=False):
    nomes = ['arialbd.ttf', 'segoeuib.ttf'] if negrito else ['arial.ttf', 'segoeui.ttf']
    for nome in nomes + ['DejaVuSans.ttf']:
        try:
            return ImageFont.truetype(nome, tamanho)
        except OSError:
            continue
    return ImageFont.load_default(size=tamanho)


def _quebrar(draw, texto, fonte, largura, max_linhas):
    """Quebra o texto (sem espaços, como uma URL) em linhas que caibam na largura."""
    linhas, atual = [], ''
    for ch in texto:
        if draw.textlength(atual + ch, font=fonte) > largura:
            linhas.append(atual)
            atual = ch
            if len(linhas) == max_linhas:
                break
        else:
            atual += ch
    else:
        linhas.append(atual)
        return linhas
    linhas[-1] = linhas[-1][:-1] + '…'
    return linhas


def _encurtar(texto, n):
    return texto if len(texto) <= n else texto[:n - 1] + '…'


def aplicar_marca_dagua(img, url, quando):
    """Acrescenta a faixa com link/data no topo e a marca d'água diagonal."""
    img = img.convert('RGB')
    w, h = img.size
    data_txt = quando.strftime('%d/%m/%Y %H:%M:%S')

    # 1) Marca d'água diagonal repetida
    texto = f'{_encurtar(url, 80)}  ·  {data_txt}'
    f_wm = _fonte(22, negrito=True)
    medida = ImageDraw.Draw(img)
    tw = int(medida.textlength(texto, font=f_wm)) + 20
    tile = Image.new('RGBA', (tw, 40), (0, 0, 0, 0))
    ImageDraw.Draw(tile).text((10, 6), texto, font=f_wm, fill=(200, 0, 0, 85))
    tile = tile.rotate(25, expand=True, resample=Image.BICUBIC)
    overlay = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    passo_x = tile.width + 60
    passo_y = tile.height + 160
    for linha, y in enumerate(range(-tile.height // 2, h, passo_y)):
        desloc = (linha % 2) * (passo_x // 2)
        for x in range(-tile.width + desloc, w, passo_x):
            overlay.paste(tile, (x, y), tile)   # recorta sozinho nas bordas
    img = Image.alpha_composite(img.convert('RGBA'), overlay).convert('RGB')

    # 2) Faixa no topo (acrescentada acima da página, não cobre o conteúdo)
    f_tit = _fonte(18, negrito=True)
    f_url = _fonte(16)
    margem = 14
    linhas = _quebrar(medida, url, f_url, w - 2 * margem, max_linhas=4)
    altura_faixa = margem + 24 + len(linhas) * 21 + margem
    final = Image.new('RGB', (w, h + altura_faixa), (33, 37, 41))
    d = ImageDraw.Draw(final)
    d.text((margem, margem), f'Página capturada em {data_txt}', font=f_tit, fill=(255, 255, 255))
    for i, linha in enumerate(linhas):
        d.text((margem, margem + 26 + i * 21), linha, font=f_url, fill=(173, 216, 255))
    final.paste(img, (0, altura_faixa))
    return final


def capturar(url):
    """Valida o link, captura a página e devolve
    (jpeg_bytes, url_final, datetime, altura_da_faixa_px).
    A altura da faixa permite à tela de recorte preservá-la ao cortar o print."""
    url = validar_url(url)
    if not _slots.acquire(timeout=60):
        raise PrintError('Muitas capturas em andamento. Tente de novo em instantes.')
    try:
        png, url_final = _capturar_png(url)
    finally:
        _slots.release()
    quando = datetime.now()
    img = Image.open(io.BytesIO(png))
    altura_pagina = img.height
    img = aplicar_marca_dagua(img, url_final or url, quando)
    out = io.BytesIO()
    img.save(out, 'JPEG', quality=JPEG_QUALITY, optimize=True)
    return out.getvalue(), url_final or url, quando, img.height - altura_pagina
