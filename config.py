import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


class Config:
    # Chave secreta de segurança do Flask (Sessões e Cookies)
    SECRET_KEY = os.environ.get('SECRET_KEY', 'palmeira-licita-secret-key-2026')

    # Caminho base para salvar documentos físicos temporários ou permanentes localmente
    BASE_DOCUMENTOS = os.environ.get('BASE_DOCUMENTOS', 'uploads')

    # Caminho para os bancos de dados
    USERS_DB_DIR = os.environ.get('USERS_DB_DIR', 'instance/users')

    # CHAVE DA INTELIGÊNCIA ARTIFICIAL (GEMINI)
    GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY', '')

    # CHAVE DO OPENROUTER (FALLBACK PARA GERAÇÃO DE SEGMENTOS / PALAVRAS-CHAVE)
    OPENROUTER_API_KEY = os.environ.get('OPENROUTER_API_KEY', '')
    OPENROUTER_MODEL = os.environ.get('OPENROUTER_MODEL', 'openrouter/free')