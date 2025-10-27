import os
import shutil
import logging
import subprocess
import sys
import time
import re
import concurrent.futures
from pathlib import Path
from typing import List, Tuple, Generator, Dict, Any
from pypdf import PdfWriter, PdfReader
from pypdf.errors import PdfReadError

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

PRECOMPRESSAO_TAMANHO_MIN_BYTES = 2 * 1024 * 1024
# Limite de páginas por arquivo de saída
MAX_PAGINAS_POR_ARQUIVO = 8500


def _processar_arquivo_individual(caminho_pdf: Path, pasta_temp: Path, gs_executavel: str | None) -> Tuple[
    str, Dict[str, Any]]:
    """
    Processa um único arquivo PDF (copia ou comprime).
    Esta função é projetada para ser executada em um processo/thread separado.
    """
    caminho_saida_temp = pasta_temp / caminho_pdf.name
    try:
        # --- MUDANÇA CRÍTICA: TRATAMENTO DE ERRO MELHORADO E CORREÇÃO DO BUG ---
        gen_compressao = None
        if not gs_executavel or caminho_pdf.stat().st_size <= PRECOMPRESSAO_TAMANHO_MIN_BYTES:
            shutil.copy(caminho_pdf, caminho_saida_temp)
            # Não logar arquivos que não necessitam compressão para reduzir o ruído no log
            msg = f"Copiado (sem compressão): {caminho_pdf.name}"
            log_detalhado = False  # Novo flag para controlar se mostra no log
        else:
            # Chama a função de compressão, que é a parte demorada
            gen_compressao = _comprimir_com_gs(str(caminho_pdf), gs_executavel,
                                               caminho_saida_str=str(caminho_saida_temp))
            # O bug acontecia aqui. Agora verificamos se o gerador não é None.
            if gen_compressao:
                list(gen_compressao)  # Apenas consome o gerador para executar a compressão
            msg = f"Pré-comprimido: {caminho_pdf.name}"
            log_detalhado = True  # Arquivos comprimidos sempre são logados

        with open(caminho_saida_temp, 'rb') as f:
            reader = PdfReader(f)
            num_paginas = len(reader.pages)
        tamanho_arquivo = caminho_saida_temp.stat().st_size
        return "SUCCESS", {"caminho": str(caminho_saida_temp), "paginas": num_paginas, "tamanho": tamanho_arquivo,
                           "log": msg, "log_detalhado": log_detalhado}

    except Exception as e:
        # Nova mensagem de erro, muito mais clara para o usuário.
        log_msg = (
            f"ERRO GRAVE ao processar '{caminho_pdf.name}'.\n"
            f"      | Causa: {type(e).__name__} - {e}\n"
            f"      | CONSEQUÊNCIA: Este arquivo foi IGNORADO e NÃO fará parte do resultado final."
        )
        return "ERROR", {"log": log_msg, "log_detalhado": True}  # Erros sempre são logados


def compilar_pdfs(pasta_origem: str, pasta_destino: str, nome_base_saida: str = "compilado_parte") -> Generator[
    str, None, None]:
    start_time = time.monotonic()
    if not os.path.isdir(pasta_origem): raise FileNotFoundError(f"ERRO: Pasta de origem não encontrada: {pasta_origem}")
    if not os.path.isdir(pasta_destino):
        try:
            os.makedirs(pasta_destino);
            yield f"INFO: Pasta de destino criada: {pasta_destino}"
        except OSError as e:
            raise PermissionError(f"ERRO: Não foi possível criar pasta de destino: {e}")

    # Extrair a data do nome da pasta de origem (se existir)
    pasta_nome = os.path.basename(pasta_origem)
    data_match = re.search(r'stj_dje_(\d{8})', pasta_nome, re.IGNORECASE)
    data_stj = data_match.group(1) if data_match else None

    if data_stj:
        yield f"INFO: Data identificada no nome da pasta: {data_stj}"
    else:
        yield "AVISO: Não foi possível identificar a data no nome da pasta. Usando formato padrão."

    gs_executavel = _encontrar_ghostscript()
    pasta_temp = Path(pasta_destino) / "temp_precompressao"
    try:
        if pasta_temp.exists(): shutil.rmtree(pasta_temp)
        pasta_temp.mkdir(parents=True, exist_ok=True)
        todos_arquivos_pdf = list(Path(pasta_origem).glob("*.pdf"))
        yield f"DEBUG: Encontrados {len(todos_arquivos_pdf)} arquivos PDF na pasta."

        # Definir padrões de saída para filtragem
        padroes_saida = ["compilado_parte", "STJ Unica", "stjsup"]
        if data_stj:
            padroes_saida.extend([f"STJ Unica {data_stj}", f"stjsup {data_stj}"])

        arquivos_origem = []
        for arquivo in todos_arquivos_pdf:
            eh_arquivo_saida = False
            for padrao in padroes_saida:
                if arquivo.name.startswith(padrao):
                    eh_arquivo_saida = True
                    break
            if not eh_arquivo_saida:
                arquivos_origem.append(arquivo)

        yield f"DEBUG: Após filtrar, restaram {len(arquivos_origem)} arquivos para processamento."

        if not arquivos_origem:
            yield "AVISO: Nenhum arquivo PDF de origem encontrado.";
            return

        arquivos_para_juncao = []
        arquivos_copiados_sem_compressao = 0  # Contador para arquivos não comprimidos

        with concurrent.futures.ThreadPoolExecutor(max_workers=os.cpu_count()) as executor:
            future_to_path = {executor.submit(_processar_arquivo_individual, path, pasta_temp, gs_executavel): path for
                              path in arquivos_origem}
            for future in concurrent.futures.as_completed(future_to_path):
                status, data = future.result()

                # Só loga detalhadamente se necessário (reduzir ruído)
                if data.get('log_detalhado', True):
                    yield data['log']
                elif 'Copiado (sem compressão)' in data['log']:
                    arquivos_copiados_sem_compressao += 1

                if status == "SUCCESS":
                    arquivos_para_juncao.append((data['caminho'], data['paginas'], data['tamanho']))

        # Loga o resumo dos arquivos copiados sem compressão
        if arquivos_copiados_sem_compressao > 0:
            yield f"INFO: {arquivos_copiados_sem_compressao} arquivos foram copiados sem necessidade de compressão."

        if not arquivos_para_juncao:
            yield "AVISO: Nenhum arquivo pôde ser processado com sucesso.";
            return

        arquivos_para_juncao.sort(key=lambda x: Path(x[0]).name)
        yield "--------------------------------------------------------"
        yield f"INFO: Pré-processamento concluído. {len(arquivos_para_juncao)} arquivo(s) válidos."

        # Lógica de divisão com limite de 8500 páginas
        grupos_de_arquivos = _agrupar_arquivos_com_limite_paginas(arquivos_para_juncao, MAX_PAGINAS_POR_ARQUIVO)

        # Definir os nomes de saída conforme as regras do STJ
        yield f"INFO: Aplicando regras de nomenclatura do STJ."

        for i, grupo in enumerate(grupos_de_arquivos):
            if not grupo: continue

            # Regras de nomenclatura específicas do STJ
            if data_stj:
                if i == 0:
                    nome_arquivo = f"STJ Unica {data_stj}"
                elif i == 1:
                    nome_arquivo = f"stjsup {data_stj}"
                else:
                    nome_arquivo = f"stjsup{i} {data_stj}"
            else:
                # Fallback para o formato antigo se não houver data
                nome_arquivo = f"{nome_base_saida}_{i + 1}"

            caminho_saida = Path(pasta_destino) / f"{nome_arquivo}.pdf"
            total_paginas_grupo = sum(item[1] for item in grupo)

            yield f"INFO: Juntando {len(grupo)} arquivos no arquivo '{nome_arquivo}.pdf' ({total_paginas_grupo} páginas)..."
            _juntar_grupo(grupo, caminho_saida)
            tamanho_mb = caminho_saida.stat().st_size / (1024 * 1024)
            yield f"INFO: -> Criado com sucesso: '{nome_arquivo}.pdf' ({tamanho_mb:.2f}MB, {total_paginas_grupo} páginas)."

    finally:
        if pasta_temp.exists():
            yield "INFO: Limpando arquivos temporários..."
            try:
                shutil.rmtree(pasta_temp)
            except OSError as e:
                yield f"AVISO: Não foi possível remover pasta temporária {pasta_temp}. Detalhes: {e}"
        end_time = time.monotonic()
        yield f"--------------------------------------------------------"
        yield f"INFO: Tempo total gasto na operação: {end_time - start_time:.2f} segundos."


def _encontrar_ghostscript() -> str | None:
    if sys.platform.startswith('win'):
        nomes_gs = ['gswin64c', 'gswin32c', 'gs']
    else:
        nomes_gs = ['gs']
    for nome in nomes_gs:
        if shutil.which(nome): return nome
    logging.warning("Ghostscript não encontrado. A compressão será desativada.")
    return None


def _agrupar_arquivos_com_limite_paginas(arquivos_pdf: List[Tuple[str, int, int]], max_paginas: int) -> List[
    List[Tuple[str, int, int]]]:
    """
    Agrupa arquivos PDFs em múltiplos grupos, garantindo que nenhum grupo tenha mais que max_paginas.
    Tenta manter a distribuição equilibrada enquanto respeita o limite máximo.
    """
    if not arquivos_pdf:
        return []

    # Se tivermos apenas um arquivo, ele vai em um grupo sozinho
    if len(arquivos_pdf) == 1:
        # Se o arquivo único tiver mais páginas que o limite, alertamos mas retornamos mesmo assim
        if arquivos_pdf[0][1] > max_paginas:
            logging.warning(f"AVISO: Arquivo único com {arquivos_pdf[0][1]} páginas excede o limite de {max_paginas}.")
        return [arquivos_pdf]

    # Ordenar arquivos por número de páginas (decrescente) para melhor distribuição
    arquivos_ordenados = sorted(arquivos_pdf, key=lambda x: x[1], reverse=True)

    # Inicializar grupos
    grupos = []
    grupo_atual = []
    paginas_no_grupo_atual = 0

    # Primeiro, vamos distribuir os arquivos grandes
    for arquivo in arquivos_ordenados:
        caminho, num_paginas, tamanho = arquivo

        # Se o arquivo sozinho exceder o limite, ele vai em um grupo próprio
        if num_paginas > max_paginas:
            logging.warning(
                f"AVISO: Arquivo {Path(caminho).name} com {num_paginas} páginas excede o limite de {max_paginas}.")
            grupos.append([arquivo])
            continue

        # Se adicionar este arquivo exceder o limite do grupo atual, começamos um novo grupo
        if paginas_no_grupo_atual + num_paginas > max_paginas and grupo_atual:
            grupos.append(grupo_atual)
            grupo_atual = []
            paginas_no_grupo_atual = 0

        # Adicionar arquivo ao grupo atual
        grupo_atual.append(arquivo)
        paginas_no_grupo_atual += num_paginas

    # Adicionar o último grupo se não estiver vazio
    if grupo_atual:
        grupos.append(grupo_atual)

    # Reordenar arquivos dentro de cada grupo pelo nome do arquivo
    for grupo in grupos:
        grupo.sort(key=lambda x: Path(x[0]).name)

    return grupos


def _juntar_grupo(grupo: List[Tuple[str, int, int]], caminho_saida: Path):
    merger = PdfWriter()
    try:
        for caminho_pdf, _, _ in grupo: merger.append(caminho_pdf)
        merger.write(caminho_saida)
    finally:
        merger.close()


def _comprimir_com_gs(caminho_entrada_str: str, gs_executavel: str, caminho_saida_str: str | None = None) -> Generator[
    str, None, None]:
    caminho_entrada = Path(caminho_entrada_str)
    no_mesmo_lugar = caminho_saida_str is None
    caminho_temp = caminho_entrada.with_name(f"{caminho_entrada.stem}_gs_temp.pdf") if no_mesmo_lugar else Path(
        caminho_saida_str)
    comando = [gs_executavel, '-sDEVICE=pdfwrite', '-dCompatibilityLevel=1.4', '-dPDFSETTINGS=/ebook', '-dNOPAUSE',
               '-dQUIET', '-dBATCH', f'-sOutputFile={str(caminho_temp)}', str(caminho_entrada)]
    try:
        flags_criacao = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        subprocess.run(comando, check=True, capture_output=True, text=True, creationflags=flags_criacao,
                       encoding='utf-8', errors='ignore')
        if no_mesmo_lugar: shutil.move(str(caminho_temp), str(caminho_entrada))
        yield "Compressão OK"  # Apenas para garantir que é um gerador
    except Exception as e:
        if not no_mesmo_lugar and not Path(caminho_saida_str).exists():
            shutil.copy(caminho_entrada, caminho_saida_str)
        raise e