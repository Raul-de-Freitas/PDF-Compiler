import os
import sys
import queue
import threading
import re
import customtkinter as ctk
from tkinter import filedialog
from PIL import Image
import pystray

# Tenta importar o compilador de PDFs
try:
    from src.pdf_compiler import compilar_pdfs
except ImportError as e:
    import tkinter as tk
    from tkinter import messagebox

    tk.Tk().withdraw()
    messagebox.showerror("Erro Crítico de Importação",
                         f"Não foi possível encontrar 'src.pdf_compiler'.\n\n"
                         f"Verifique se:\n"
                         f"1. A pasta 'src' e o arquivo 'main.py' estão no mesmo diretório.\n"
                         f"2. A pasta 'src' contém um arquivo '__init__.py' (pode ser vazio).\n\n"
                         f"Erro: {e}")
    exit()


# ==============================================================================
# --- RESOLUÇÃO DE CAMINHOS PARA O EXECUTÁVEL  ---
# ==============================================================================
def resource_path(relative_path):
    """ Retorna o caminho absoluto para o recurso, funcionando para dev e para o PyInstaller """
    try:
        # PyInstaller cria uma pasta temporária e armazena o caminho em _MEIPASS
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)


# ==============================================================================
# --- CONSTANTES E CONFIGURAÇÃO GLOBAL ---
# ==============================================================================
APP_VERSION = "1.0.0"
APP_NAME = "STJ Compiler"  # Renomeado para STJ Compiler
WINDOW_WIDTH = 800
WINDOW_HEIGHT = 600
ICON_FILE = resource_path("icon.ico")


# ==============================================================================
# --- CLASSES AUXILIARES E DE DIÁLOGO ---
# ==============================================================================
class BaseDialog(ctk.CTkToplevel):
    """Classe base para todos os diálogos, com posicionamento automático no canto inferior direito."""

    def __init__(self, master=None, title="Dialog", width=350, height=150):
        super().__init__(master)
        self.title(title)
        self.lift()
        self.attributes("-topmost", True)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.after(100, lambda: self.position_dialog(width, height))

        if master:
            self.transient(master)
        self.grab_set()

    def position_dialog(self, width, height):
        self.update_idletasks()

        # Centralizar a caixa de diálogo sobre a janela principal
        if self.master:
            master_x = self.master.winfo_rootx()
            master_y = self.master.winfo_rooty()
            master_width = self.master.winfo_width()
            master_height = self.master.winfo_height()

            # Calcular posição central
            x = master_x + (master_width - width) // 2
            y = master_y + (master_height - height) // 2
        else:
            # Fallback para tela inteira se não tiver master
            screen_width = self.winfo_screenwidth()
            screen_height = self.winfo_screenheight()
            x = (screen_width - width) // 2
            y = (screen_height - height) // 2

        self.geometry(f"{width}x{height}+{x}+{y}")
        self.lift()  # Garante que a janela fique em cima
        self.attributes("-topmost", True)  # Mantém no topo

    def _on_close(self):
        self.attributes("-topmost", False)  # Remove a propriedade topmost antes de destruir
        self.destroy()


class CTkMessagebox(BaseDialog):
    def __init__(self, master, title="Mensagem", message="...", width=400, height=180):
        super().__init__(master, title=title, width=width, height=height)

        label = ctk.CTkLabel(self, text=message, wraplength=width - 40)
        label.grid(row=0, column=0, padx=20, pady=20, sticky="nsew")

        button_frame = ctk.CTkFrame(self, fg_color="transparent")
        button_frame.grid(row=1, column=0, padx=20, pady=(0, 20), sticky="s")

        button = ctk.CTkButton(button_frame, text="OK", command=self.destroy, width=100)
        button.pack(side="right")

        self.wait_window()


# ==============================================================================
# --- COMPONENTES DA INTERFACE ---
# ==============================================================================
class LogFrame(ctk.CTkScrollableFrame):
    """Frame para exibir logs com formatação de cores"""

    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        self.grid_columnconfigure(0, weight=1)
        self.text_widget = ctk.CTkTextbox(self, wrap="word", height=200)
        self.text_widget.grid(row=0, column=0, sticky="nsew", padx=5, pady=5)
        self.text_widget.configure(state="disabled")

    def log(self, message):
        """Adiciona uma mensagem de log com formatação de cor baseada no conteúdo"""
        self.text_widget.configure(state="normal")

        # Inserir mensagem com cor apropriada
        if "ERRO" in message or "CRÍTICO" in message:
            self.text_widget.insert("end", f"{message}\n", "error")
        elif "AVISO" in message:
            self.text_widget.insert("end", f"{message}\n", "warning")
        elif "INFO" in message:
            self.text_widget.insert("end", f"{message}\n", "info")
        elif "SUCESSO" in message:
            self.text_widget.insert("end", f"{message}\n", "success")
        else:
            self.text_widget.insert("end", f"{message}\n", "default")

        # Configurar tags de cor
        self.text_widget.tag_config("error", foreground="#ff5555")
        self.text_widget.tag_config("warning", foreground="#ffaa55")
        self.text_widget.tag_config("info", foreground="#aaaaff")
        self.text_widget.tag_config("success", foreground="#55aa55")
        self.text_widget.tag_config("default", foreground="#ffffff")

        self.text_widget.configure(state="disabled")
        self.text_widget.see("end")

    def clear(self):
        """Limpa o conteúdo do log"""
        self.text_widget.configure(state="normal")
        self.text_widget.delete("1.0", "end")
        self.text_widget.configure(state="disabled")


class MainApplication(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} v{APP_VERSION}")
        self.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        if os.path.exists(ICON_FILE):
            self.iconbitmap(ICON_FILE)

        self.pasta_origem = ctk.StringVar()
        self.pasta_destino = ctk.StringVar()
        self.nome_saida = ctk.StringVar(value="")  # Removido valor padrão, será determinado automaticamente

        self.log_queue = queue.Queue()
        # self.tray_icon = None

        # Configuração de aparência
        ctk.set_appearance_mode("System")  # "System", "Dark", "Light"
        ctk.set_default_color_theme("blue")  # "blue", "green", "dark-blue"

        self.create_widgets()
        self.protocol("WM_DELETE_WINDOW", self._hide_or_quit)
        # self.setup_system_tray()

        # Iniciar processamento de logs
        self.after(100, self.processar_fila_de_logs)

    def create_widgets(self):
        # Frame principal com grid layout
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        # Título e descrição
        header_frame = ctk.CTkFrame(self)
        header_frame.grid(row=0, column=0, padx=10, pady=10, sticky="ew")

        ctk.CTkLabel(header_frame, text=APP_NAME, font=("", 24, "bold")).pack(pady=(10, 0))
        ctk.CTkLabel(header_frame, text="Compilador de arquivos PDF do STJ", font=("", 14)).pack(pady=(0, 10))

        # Frame de seleção de pastas
        folder_frame = ctk.CTkFrame(self)
        folder_frame.grid(row=1, column=0, padx=10, pady=10, sticky="ew")
        folder_frame.grid_columnconfigure(1, weight=1)

        # Pasta de origem
        ctk.CTkLabel(folder_frame, text="Pasta de Origem:", font=("", 12, "bold")).grid(row=0, column=0, padx=10,
                                                                                        pady=(10, 5), sticky="w")
        origem_entry = ctk.CTkEntry(folder_frame, textvariable=self.pasta_origem, state="readonly")
        origem_entry.grid(row=0, column=1, padx=10, pady=(10, 5), sticky="ew")
        ctk.CTkButton(folder_frame, text="Selecionar", command=self.selecionar_origem, width=100).grid(row=0, column=2,
                                                                                                       padx=10,
                                                                                                       pady=(10, 5))

        # Pasta de destino
        ctk.CTkLabel(folder_frame, text="Pasta de Destino:", font=("", 12, "bold")).grid(row=1, column=0, padx=10,
                                                                                         pady=(5, 10), sticky="w")
        destino_entry = ctk.CTkEntry(folder_frame, textvariable=self.pasta_destino, state="readonly")
        destino_entry.grid(row=1, column=1, padx=10, pady=(5, 10), sticky="ew")
        ctk.CTkButton(folder_frame, text="Selecionar", command=self.selecionar_destino, width=100).grid(row=1, column=2,
                                                                                                        padx=10,
                                                                                                        pady=(5, 10))

        # Remoção do frame de configurações avançadas (não é mais necessário)
        # Botão de compilação diretamente abaixo das pastas
        self.compile_button = ctk.CTkButton(
            self,
            text="Compilar PDFs",
            font=("", 14, "bold"),
            command=self.iniciar_compilacao,
            height=40,
            fg_color="#2CC985",
            hover_color="#28A870"
        )
        self.compile_button.grid(row=2, column=0, padx=10, pady=10, sticky="ew")

        # Frame de log
        log_label_frame = ctk.CTkFrame(self)
        log_label_frame.grid(row=3, column=0, padx=10, pady=(5, 0), sticky="new")
        ctk.CTkLabel(log_label_frame, text="Log de Operações", font=("", 12, "bold")).pack(padx=10, pady=5, anchor="w")

        self.log_frame = LogFrame(self)
        self.log_frame.grid(row=4, column=0, padx=10, pady=(0, 10), sticky="nsew")

        # Barra de status
        self.status_bar = ctk.CTkLabel(self, text="Pronto para iniciar.", anchor="w", height=25)
        self.status_bar.grid(row=5, column=0, padx=10, pady=(0, 5), sticky="ew")

        # Adicionar assinatura (novo código)
        signature_frame = ctk.CTkFrame(self, fg_color="transparent")
        signature_frame.grid(row=6, column=0, padx=10, pady=(0, 5), sticky="ew")

        signature = ctk.CTkLabel(
            signature_frame,
            text="Feito por Raul de Freitas",
            font=("", 9, "italic"),
            text_color="#888888",  # Cor cinza sutil
            anchor="e"  # Alinhado à direita
        )
        signature.pack(side="right", padx=5)

    def selecionar_origem(self):
        caminho = filedialog.askdirectory(title="Selecione a pasta com os PDFs de Origem")
        if caminho:
            self.pasta_origem.set(caminho)
            pasta_nome = os.path.basename(caminho)
            # Extrair a data do nome da pasta usando regex
            data_match = re.search(r'stj_dje_(\d{8})', pasta_nome, re.IGNORECASE)
            if data_match:
                data = data_match.group(1)
                self.log_frame.log(f"INFO: Pasta de origem definida: {caminho}")
                self.log_frame.log(f"INFO: Data identificada: {data}")
            else:
                self.log_frame.log(f"AVISO: Pasta de origem não segue o padrão 'stj_dje_YYYYMMDD': {caminho}")
                self.log_frame.log("AVISO: A nomenclatura automática pode não funcionar corretamente.")

    def selecionar_destino(self):
        caminho = filedialog.askdirectory(title="Selecione a pasta para salvar os PDFs Compilados")
        if caminho:
            self.pasta_destino.set(caminho)
            self.log_frame.log(f"INFO: Pasta de destino definida: {caminho}")

    def iniciar_compilacao(self):
        origem, destino = self.pasta_origem.get(), self.pasta_destino.get()
        nome_saida = self.nome_saida.get()

        if not origem or not destino:
            CTkMessagebox(self, title="Pastas não selecionadas",
                          message="Por favor, selecione as pastas de origem e destino.")
            return

        self.log_frame.clear()
        self.log_frame.log("================ INICIANDO COMPILAÇÃO ================")
        self.compile_button.configure(state="disabled", text="Processando...", fg_color="#888888",
                                      hover_color="#888888")
        self.status_bar.configure(text="Iniciando processo de compilação...")  # Adicione esta linha

        # Iniciar thread de compilação
        threading.Thread(
            target=self.thread_compilacao,
            args=(origem, destino, nome_saida),
            daemon=True
        ).start()

    def thread_compilacao(self, origem, destino, nome_saida):
        try:
            for mensagem in compilar_pdfs(origem, destino, nome_saida):
                self.log_queue.put(mensagem)
            self.log_queue.put(("SIGNAL", "SUCCESS", destino))
        except Exception as e:
            self.log_queue.put(("SIGNAL", "ERROR", f"ERRO CRÍTICO NO PROCESSO: {e}"))
        finally:
            self.log_queue.put(("SIGNAL", "END_PROCESS", None))

    def processar_fila_de_logs(self):
        try:
            while True:
                item = self.log_queue.get_nowait()
                if isinstance(item, tuple) and item[0] == "SIGNAL":
                    _, status, data = item
                    if status == "END_PROCESS":
                        self.compile_button.configure(
                            state="normal",
                            text="Compilar PDFs",
                            fg_color="#2CC985",
                            hover_color="#28A870"
                        )
                        self.status_bar.configure(text="Pronto para iniciar.")
                    elif status == "SUCCESS":
                        self.log_frame.log("--- PROCESSO CONCLUÍDO COM SUCESSO! ---")
                        self.status_bar.configure(text="Compilação concluída com sucesso!")
                        try:
                            os.startfile(data)
                            self.log_frame.log("Pasta de destino aberta no Explorer.")
                        except:
                            self.log_frame.log(
                                f"AVISO: Não foi possível abrir a pasta de destino '{data}' automaticamente.")
                    elif status == "ERROR":
                        self.log_frame.log(data)
                        self.status_bar.configure(text="Erro durante a compilação. Verifique o log.")
                else:
                    self.log_frame.log(item)
                    # Atualiza a barra de status com mensagens relevantes
                    if isinstance(item, str):
                        if "Iniciando pré-compressão" in item:
                            self.status_bar.configure(text="Comprimindo arquivos...")
                        elif "Juntando" in item and "arquivos" in item:
                            self.status_bar.configure(text="Juntando arquivos PDF...")
                        elif "Pré-processamento concluído" in item:
                            self.status_bar.configure(text="Pré-processamento concluído, iniciando compilação...")
        except queue.Empty:
            pass
        finally:
            self.after(100, self.processar_fila_de_logs)

    def _hide_or_quit(self):
        # """Minimiza para a bandeja do sistema ou fecha o aplicativo"""
        # if self.tray_icon and self.tray_icon.visible:
        #     CTkMessagebox(
        #         self, title="Minimizado",
        #         message="A aplicação foi minimizada para a bandeja do sistema (próximo ao relógio).\n\nPara fechar, clique com o botão direito no ícone e selecione 'Sair'.",
        #     )
        #     self.withdraw()
        # else:
            self.quit()

    def _show_window(self, icon, item):
        """Restaura a janela a partir do ícone da bandeja"""
        self.deiconify()
        self.lift()
        self.focus_force()

    def _quit_app(self, icon, item):
        # """Fecha o aplicativo a partir do menu da bandeja"""
        # if self.tray_icon:
        #     self.tray_icon.stop()
        self.quit()

    # def setup_system_tray(self):
    #     """Configura o ícone na bandeja do sistema"""
    #     try:
    #         # Cria um ícone padrão se o ícone personalizado não estiver disponível
    #         if os.path.exists(ICON_FILE):
    #             image = Image.open(ICON_FILE)
    #         else:
    #             image = Image.new("RGB", (64, 64), color="blue")
    #
    #         menu = (
    #             pystray.MenuItem("Mostrar", self._show_window, default=True),
    #             pystray.MenuItem("Sair", self._quit_app)
    #         )
    #
    #         self.tray_icon = pystray.Icon(APP_NAME, image, f"{APP_NAME} v{APP_VERSION}", menu)
    #         threading.Thread(target=self.tray_icon.run, daemon=True).start()
    #     except Exception as e:
    #         print(f"Erro ao criar ícone na bandeja: {e}")
    #         # Se a criação do ícone falhar, a aplicação continuará funcionando normalmente


if __name__ == "__main__":
    app = MainApplication()
    try:
        app.mainloop()
    except KeyboardInterrupt:
        # if app.tray_icon:
        #     app.tray_icon.stop()
        app.quit()