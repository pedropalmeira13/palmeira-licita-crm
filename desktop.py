import os
import time
import threading
import webbrowser
import urllib.request
import webview
from app import create_app

try:
    import webview.menu as wm
except Exception:
    wm = None

HOST = '127.0.0.1'
PORT = 5000
URL = f'http://{HOST}:{PORT}'
ZOOM_PADRAO = 0.85  # Ajuste aqui se preferir (ex: 0.80 para mais longe, 0.90 para mais perto)


def servidor_ativo(timeout=0.8):
    try:
        with urllib.request.urlopen(f'{URL}/healthcheck', timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def iniciar_servidor():
    try:
        flask_app = create_app(iniciar_workers=True)
    except TypeError:
        flask_app = create_app()

    flask_app.run(
        host=HOST,
        port=PORT,
        debug=False,
        use_reloader=False,
        threaded=True,
    )


def aguardar_servidor(timeout=20):
    inicio = time.time()
    while time.time() - inicio < timeout:
        if servidor_ativo(timeout=1):
            return True
        time.sleep(0.25)
    return False


JS_DESKTOP = f"""
(function () {{
    var ZOOM_PADRAO = {ZOOM_PADRAO};

    function aplicarZoom(valor) {{
        var z = Math.min(1.50, Math.max(0.50, Math.round(valor * 100) / 100));
        document.documentElement.style.zoom = String(z);
        try {{ localStorage.setItem('crm_desktop_zoom', String(z)); }} catch (e) {{}}
        return z;
    }}

    function obterZoomAtual() {{
        try {{
            var salvo = parseFloat(localStorage.getItem('crm_desktop_zoom'));
            if (!isNaN(salvo) && salvo >= 0.5 && salvo <= 1.5) return salvo;
        }} catch (e) {{}}
        return ZOOM_PADRAO;
    }}

    window.__crmAjustarZoom = function (delta) {{
        return aplicarZoom(obterZoomAtual() + delta);
    }};
    window.__crmDefinirZoom = function (valor) {{
        return aplicarZoom(valor);
    }};

    aplicarZoom(obterZoomAtual());

    if (window.__crmDesktopEventos) return;
    window.__crmDesktopEventos = true;

    document.addEventListener('keydown', function (e) {{
        if (!e.ctrlKey) return;

        if (e.key === '-' || e.key === '_') {{
            e.preventDefault();
            window.__crmAjustarZoom(-0.05);
        }} else if (e.key === '+' || e.key === '=') {{
            e.preventDefault();
            window.__crmAjustarZoom(0.05);
        }} else if (e.key === '0') {{
            e.preventDefault();
            window.__crmDefinirZoom(ZOOM_PADRAO);
        }} else if (e.key.toLowerCase() === 'n') {{
            e.preventDefault();
            if (window.pywebview && window.pywebview.api) {{
                window.pywebview.api.nova_janela(window.location.href);
            }}
        }}
    }});

    function tratarCliqueLink(e) {{
        var link = e.target && e.target.closest ? e.target.closest('a[href]') : null;
        if (!link) return;
        var href = link.href;
        if (!href || href.startsWith('javascript:') || href.startsWith('#')) return;

        var abrirEmNova = e.ctrlKey || e.button === 1;
        if (!abrirEmNova) return;

        e.preventDefault();
        if (window.pywebview && window.pywebview.api) {{
            window.pywebview.api.abrir_url(href);
        }}
    }}

    document.addEventListener('click', tratarCliqueLink);
    document.addEventListener('auxclick', tratarCliqueLink);
}})();
"""


def _injetar_js(janela):
    try:
        janela.evaluate_js(JS_DESKTOP)
    except Exception:
        pass


def _janela_ativa():
    win = webview.active_window()
    if win is not None:
        return win
    return webview.windows[-1] if webview.windows else None


class ApiDesktop:
    def nova_janela(self, url=None):
        abrir_janela(url or URL)

    def abrir_url(self, url):
        if not url:
            return
        if url.startswith(URL):
            abrir_janela(url)
        else:
            webbrowser.open(url)


api = ApiDesktop()


def abrir_janela(url=URL, maximizada=False):
    janela = webview.create_window(
        title='Palmeira Licita CRM',
        url=url,
        width=1366,
        height=820,
        min_size=(960, 620),
        maximized=maximizada,
        zoomable=True,
        js_api=api,
    )
    janela.events.loaded += lambda: _injetar_js(janela)
    return janela


def _duplicar_tela_atual():
    win = _janela_ativa()
    url_atual = win.get_current_url() if win else URL
    abrir_janela(url_atual or URL)


def _ajustar_zoom_menu(delta=None, fixo=None):
    win = _janela_ativa()
    if not win:
        return
    if fixo is not None:
        win.evaluate_js(f'window.__crmDefinirZoom && window.__crmDefinirZoom({fixo});')
    elif delta is not None:
        win.evaluate_js(f'window.__crmAjustarZoom && window.__crmAjustarZoom({delta});')


def montar_menu():
    if not wm:
        return []
    return [
        wm.Menu('Janelas', [
            wm.MenuAction('Nova Janela (Início)', lambda: abrir_janela(URL)),
            wm.MenuAction('Duplicar Tela Atual (Ctrl+N)', _duplicar_tela_atual),
        ]),
        wm.Menu('Zoom', [
            wm.MenuAction('Diminuir Zoom (Ctrl + -)', lambda: _ajustar_zoom_menu(delta=-0.05)),
            wm.MenuAction('Aumentar Zoom (Ctrl + +)', lambda: _ajustar_zoom_menu(delta=0.05)),
            wm.MenuAction('Zoom Padrão (85%)', lambda: _ajustar_zoom_menu(fixo=ZOOM_PADRAO)),
            wm.MenuAction('Zoom 100%', lambda: _ajustar_zoom_menu(fixo=1.0)),
        ]),
    ]


if __name__ == '__main__':
    os.chdir(os.path.dirname(os.path.abspath(__file__)))

    # Só sobe o Flask se ele ainda não estiver rodando na porta 5000
    servidor_proprio = False
    if not servidor_ativo():
        servidor_proprio = True
        thread_flask = threading.Thread(target=iniciar_servidor, daemon=True)
        thread_flask.start()
        aguardar_servidor()

    abrir_janela(URL, maximizada=True)

    webview.start(menu=montar_menu(), private_mode=False)

    # Só encerra o Flask quando a última janela do processo principal for fechada
    if servidor_proprio:
        os._exit(0)