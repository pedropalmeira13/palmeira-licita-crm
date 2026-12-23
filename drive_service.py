import os
import time
import tempfile
from flask import session
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ['https://www.googleapis.com/auth/drive.file']

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_PATH = os.path.join(BASE_DIR, 'credentials.json')

def obter_caminho_token():
    # ---> SOLUÇÃO DO BUG: Busca o arquivo baseado exclusivamente no email do CRM <---
    email_usuario = session.get('usuario_email')
    if not email_usuario:
        return None
    
    email_limpo = email_usuario.replace('@', '_at_').replace('.', '_')
    return os.path.join(BASE_DIR, f'token_{email_limpo}.json')

def obter_servico_drive():
    token_path = obter_caminho_token()
    creds = None
    
    if token_path and os.path.exists(token_path):
        creds = Credentials.from_authorized_user_file(token_path, SCOPES)
    
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None
        
        if not creds:
            raise PermissionError("Sua conexão com o Google Drive expirou ou não existe. Conecte novamente pela barra lateral.")
            
    return build('drive', 'v3', credentials=creds)

def criar_pasta_drive(nome_pasta, pasta_pai_id=None):
    service = obter_servico_drive()
    query = f"name = '{nome_pasta}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    if pasta_pai_id:
        query += f" and '{pasta_pai_id}' in parents"
    
    results = service.files().list(q=query, spaces='drive', fields='files(id, webViewLink)').execute()
    files = results.get('files', [])
    
    if files:
        return files[0]['id'], files[0]['webViewLink']
    
    metadata = {
        'name': nome_pasta,
        'mimeType': 'application/vnd.google-apps.folder'
    }
    if pasta_pai_id:
        metadata['parents'] = [pasta_pai_id]
    
    pasta = service.files().create(body=metadata, fields='id, webViewLink').execute()
    return pasta.get('id'), pasta.get('webViewLink')

def fazer_upload_arquivo_drive(file_storage, nome_arquivo, pasta_destino_id):
    service = obter_servico_drive()
    
    diretorio_temp = tempfile.gettempdir()
    nome_unico = f"temp_{int(time.time() * 1000)}_{nome_arquivo}"
    temp_path = os.path.join(diretorio_temp, nome_unico)
    
    file_storage.save(temp_path)
    
    media = None
    try:
        metadata = {
            'name': nome_arquivo,
            'parents': [pasta_destino_id]
        }
        media = MediaFileUpload(temp_path, resumable=True)
        arquivo = service.files().create(body=metadata, media_body=media, fields='id, webViewLink').execute()
        return arquivo.get('webViewLink')
    finally:
        if media:
            del media
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass