"""Menu Claude de Cuvio (V0.18.0) : autoriser le pilotage, installer le
connecteur dans Claude Desktop, voir quand Claude lit le projet."""

from __future__ import annotations

from PySide6.QtCore import QObject, QSettings, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from cuvio.claude_connector.bridge import ClaudeBridge
from cuvio.claude_connector.tools import ClaudeTools

SETTING_ENABLED = "claude/autorise"


def refresh_connector_copy() -> None:
    """V0.18.1 : la copie du connecteur lancée par Claude Desktop suit la version de
    Cuvio (le connecteur installé passe la main à une copie plus récente)."""

    try:
        from cuvio.claude_connector.install import SERVER_FILE, connector_folder

        target = connector_folder() / "mcp_server.py"
        fresh = SERVER_FILE.read_bytes()
        if not target.is_file() or target.read_bytes() != fresh:
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix(".tmp")
            temp.write_bytes(fresh)
            temp.replace(target)
    except OSError:
        pass

ACTIVITY_LABELS = {
    "get_status": "regarde l'état du projet",
    "get_timeline": "lit la timeline",
    "list_media": "regarde les médias",
    "get_transcript": "lit la transcription",
    "get_frame": "regarde l'image",
    "list_commands": "regarde les commandes",
    "search_sounds": "cherche un son",
    "analyze_rushes": "analyse les rushs",
    "get_job": "suit un calcul",
    "get_rush_analysis": "étudie un rush",
    "get_media_frames": "regarde un rush",
    "list_effects": "regarde les effets",
    "import_media": "importe des médias",
    "new_sequence": "crée une séquence",
    "open_sequence": "ouvre une séquence",
    "assemble": "monte",
    "edit_clips": "règle des clips",
    "split": "coupe",
    "delete_clips": "supprime des clips",
    "cut_ranges": "retire des passages",
    "apply_effect": "pose un effet",
    "add_title": "écrit un titre",
    "edit_title": "modifie un titre",
    "delete_title": "supprime un titre",
    "add_transition": "pose une transition",
    "exchange_xml": "échange avec Premiere / DaVinci",
    "add_sound": "pose un son",
    "add_music": "pose la musique",
    "add_marker": "pose des marqueurs",
    "make_subtitles": "sous-titre",
    "select": "sélectionne",
    "seek": "déplace la tête de lecture",
    "run_command": "lance une commande",
    "undo": "annule",
    "redo": "rétablit",
    "save_project": "enregistre",
    "export_video": "prépare l'export",
    "color_grade": "corrige la couleur",
    "speed_effect": "joue sur la vitesse",
    "clean_audio": "nettoie la voix",
    "get_editing_guide": "relit la méthode de montage",
    # V0.18.3
    "get_manual": "lit le manuel de Cuvio",
    "review_edit": "relit le montage",
    "expert_review": "expertise le montage",
    "create_multicam": "crée une séquence multicam",
    "switch_angle": "change d'angle",
    "auto_multicam": "monte la séquence multicam",
    "auto_zoom": "lance l'autozoom",
    "stabilize": "stabilise",
    "cutout_subject": "détoure",
    "blur_faces": "floute des visages",
    "reframe_subject": "cadre sur le sujet",
    "detect_scenes": "cherche les changements de plan",
    "remove_silences": "retire les silences",
    "clip_effects": "règle les effets du clip",
    "animate_clip": "anime un clip",
    "layout_clips": "met en page",
    "set_format": "change le format",
    "audio_edit": "travaille le son",
    "edit_subtitles": "corrige les sous-titres",
    "music_beats": "écoute le rythme de la musique",
    "music_edit": "monte sur la musique",
    "swap_moment": "change de moment",
    "find_files": "cherche des fichiers",
    # V0.18.6
    "search_visuals": "cherche des images sur internet",
    "add_visual": "pose un visuel",
    "listen_audio": "écoute le montage",
    "fix_edit": "corrige le montage",
    "add_card": "pose une carte animée",
    "make_version": "crée une autre version",
    "translate_subtitles": "traduit les sous-titres",
    "publish_kit": "prépare la publication",
    "use_style": "regarde tes styles",
    "search_audio": "cherche des sons et musiques sur internet",
    "add_audio": "télécharge et pose un son",
    "manage_sequence": "range les séquences",
    "preview_range": "regarde un passage en mouvement",
    "make_highlights": "choisit les meilleurs moments",
    "attention_map": "cherche où l'attention baisse",
    "copy_style": "copie le style d'une vidéo",
}


class ClaudeLink(QObject):
    def __init__(self, window, *, settings: QSettings | None = None) -> None:
        super().__init__(window)
        self.window = window
        self.settings = settings or QSettings()
        self.tools = ClaudeTools(window)
        self.bridge = ClaudeBridge(self.tools, self)
        self.bridge.activity.connect(self._on_activity)
        self.badge = QLabel()
        self.badge.setObjectName("claudeBadge")
        self.badge.setToolTip("Claude peut lire ce projet (menu Claude).")
        self.badge.hide()
        window.statusBar().addPermanentWidget(self.badge)
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self._show_idle)
        # V0.18.12 : journal d'activité, tâches de fond visibles.
        from cuvio.ui.claude_panel import ClaudeActivity, ClaudeJobsBar

        self.activity = ClaudeActivity(self)
        self.bridge.called.connect(self._on_called)
        self.jobs_bar = ClaudeJobsBar(self)
        window.statusBar().addPermanentWidget(self.jobs_bar)
        if self.enabled_setting():
            self.set_enabled(True, quiet=True)

    # -- autorisation --------------------------------------------------------------

    def enabled_setting(self) -> bool:
        try:
            return bool(self.settings.value(SETTING_ENABLED, False, type=bool))
        except Exception:  # noqa: BLE001
            return False

    @property
    def enabled(self) -> bool:
        return self.bridge.running

    def toggle(self) -> None:
        self.set_enabled(not self.enabled)

    def set_enabled(self, on: bool, *, quiet: bool = False) -> bool:
        if on:
            refresh_connector_copy()
            ok = self.bridge.start()
            if not ok and not quiet:
                QMessageBox.warning(self.window, "Claude",
                                    "Cuvio n'a pas pu ouvrir le pont local pour Claude.")
        else:
            self.bridge.stop()
            ok = True
        self.settings.setValue(SETTING_ENABLED, bool(on and ok))
        self._show_idle()
        if not quiet:
            self.window.statusBar().showMessage(
                "Claude peut lire ce projet." if self.enabled
                else "Claude ne peut plus accéder à Cuvio.", 5000)
        return ok

    def shutdown(self) -> None:
        self.jobs_bar.timer.stop()
        self.bridge.stop()

    # -- bandeau -------------------------------------------------------------------

    def _show_idle(self) -> None:
        if self.enabled:
            self.badge.setText("● Claude")
            self.badge.setStyleSheet("color: #d97757; padding: 0 6px;")
            self.badge.show()
        else:
            self.badge.hide()

    def _on_called(self, info: dict) -> None:
        self.activity.finished(info)
        if not info.get("ok") and not str(info.get("tool") or "").startswith("_"):
            self.badge.setText("● Claude : action refusée (menu Claude › Activité)")
            self.badge.setStyleSheet("color: #c0392b; font-weight: 600; padding: 0 6px;")
            self.badge.show()
            self._idle.start(6000)

    def stop_claude(self) -> None:
        """V0.18.12 : arrête les tâches de fond et coupe le pont."""

        stopped = self.jobs_bar.cancel_all()
        self.set_enabled(False, quiet=True)
        try:
            from cuvio.services.diagnostic_service import diagnostic_log

            diagnostic_log("claude_stopped", jobs=stopped)
        except Exception:  # noqa: BLE001
            pass
        self.window.statusBar().showMessage(
            f"Claude arrêté ({stopped} tâche(s) annulée(s)). Menu Claude › Autoriser pour "
            "le rebrancher.", 8000)

    def show_activity(self) -> None:
        self.activity.show()

    def show_credits(self) -> None:
        from cuvio.ui.claude_panel import show_credits

        show_credits(self.window)

    def show_online_sounds(self) -> None:
        # V0.18.13 : la recherche en ligne vit dans l'onglet Sons (aussi sans Claude).
        opener = getattr(self.window, "_show_online_sounds", None)
        if opener is not None:
            opener()
            return
        from cuvio.ui.claude_panel import OnlineSoundsDialog

        if getattr(self, "_sounds_dialog", None) is None:
            self._sounds_dialog = OnlineSoundsDialog(self)
        self._sounds_dialog.show()
        self._sounds_dialog.raise_()

    def _on_activity(self, method: str) -> None:
        self.activity.started(method)
        if method.startswith("_"):          # le connecteur vérifie juste la liste des outils
            return
        self.badge.setText(f"● {self.agent_name()} {ACTIVITY_LABELS.get(method, 'travaille')}…")
        self.badge.setStyleSheet("color: #d97757; font-weight: 600; padding: 0 6px;")
        self.badge.show()
        self._idle.start(4000)

    def agent_name(self) -> str:
        """V0.23.1 : « ChatGPT » quand c'est l'application ChatGPT (ou Codex) qui pilote."""

        name = str(getattr(self.bridge, "client_name", "") or "").lower()
        if any(word in name for word in ("chatgpt", "codex", "openai")):
            return "ChatGPT"
        return "Claude"

    # -- installation --------------------------------------------------------------

    def install_chatgpt(self) -> None:
        """V0.23.1 : branche Cuvio sur l'application ChatGPT pour ordinateur."""

        from cuvio.claude_connector.install import (
            chatgpt_manual,
            install_into_chatgpt,
            manual_config,
        )

        if not self.enabled:
            self.set_enabled(True, quiet=True)
        try:
            manual_config()              # copie le connecteur à sa place
        except OSError as exc:
            QMessageBox.warning(self.window, "ChatGPT", f"Connecteur non créé : {exc}")
            return
        command, script = chatgpt_manual()
        dialog = QDialog(self.window)
        dialog.setWindowTitle("Connecteur ChatGPT")
        layout = QVBoxLayout(dialog)
        text = QLabel(
            "<b>1.</b> Installe et ouvre l'application <b>ChatGPT pour ordinateur</b> "
            "(Windows), connectée à ton compte.<br>"
            "<b>2.</b> Clique sur <b>Brancher ChatGPT</b> : Cuvio ajoute le serveur "
            "« cuvio » dans la configuration de ChatGPT (fichier partagé avec Codex, une "
            "copie de l'ancien est gardée à côté).<br>"
            "<b>3.</b> Quitte ChatGPT complètement, rouvre-le, vérifie dans "
            "<b>Paramètres › Serveurs MCP</b> (ou tape <i>/mcp</i>), puis demande par exemple : "
            "<i>« Résume mon montage Cuvio. »</i><br><br>"
            "Cuvio doit rester ouvert, avec <b>Claude › Autoriser Claude à piloter Cuvio</b> "
            "coché (la même case sert pour ChatGPT ; c'est fait). ChatGPT demande ta "
            "confirmation avant chaque modification du montage.<br><br>"
            "<span style='color:#888'>Le site chatgpt.com ne peut pas se brancher sur un "
            "logiciel du PC : il faut l'application. Si le bouton ne suffit pas : "
            "Paramètres › Serveurs MCP › Ajouter un serveur, type STDIO, avec ces valeurs.</span>")
        text.setWordWrap(True)
        layout.addWidget(text)
        block = QPlainTextEdit(f"Nom : cuvio\nCommande : {command}\nArgument : {script}")
        block.setReadOnly(True)
        block.setMaximumHeight(90)
        layout.addWidget(block)
        result = QLabel("")
        result.setWordWrap(True)
        layout.addWidget(result)
        buttons = QDialogButtonBox()
        plug = QPushButton("Brancher ChatGPT")
        plug.setDefault(True)
        buttons.addButton(plug, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("Fermer")
        buttons.rejected.connect(dialog.reject)

        def plug_in() -> None:
            try:
                path = install_into_chatgpt()
            except (OSError, ValueError) as exc:
                result.setText(f"<b>Rien n'a été modifié</b> : {exc}. Ajoute le serveur à la "
                               "main avec les valeurs ci-dessus.")
            else:
                result.setText("<b>C'est branché.</b> Quitte ChatGPT complètement puis rouvre-le."
                               f"<br><span style='color:#888'>{path}</span>")

        plug.clicked.connect(plug_in)
        layout.addWidget(buttons)
        dialog.resize(620, 420)
        dialog.setModal(False)
        dialog.show()
        self._chatgpt_dialog = dialog
        self._plug_in_chatgpt = plug_in

    def install(self) -> None:
        """Branche Cuvio sur Claude Desktop : écrit l'entrée dans sa configuration."""

        from cuvio.claude_connector.install import (
            build_bundle,
            install_into_claude_desktop,
            manual_config,
            reveal,
        )

        if not self.enabled:
            self.set_enabled(True, quiet=True)
        try:
            config = manual_config()
        except OSError as exc:
            QMessageBox.warning(self.window, "Claude", f"Connecteur non créé : {exc}")
            return
        dialog = QDialog(self.window)
        dialog.setWindowTitle("Connecteur Claude")
        layout = QVBoxLayout(dialog)
        text = QLabel(
            "<b>1.</b> Installe et ouvre <b>Claude Desktop</b> (claude.ai/download), "
            "connecté à ton compte.<br>"
            "<b>2.</b> Clique sur <b>Brancher Claude Desktop</b> : Cuvio ajoute lui-même "
            "ce qu'il faut dans la configuration de Claude (une copie de l'ancienne est "
            "gardée à côté).<br>"
            "<b>3.</b> Quitte Claude complètement (icône près de l'horloge › Quitter), "
            "rouvre-le, puis demande par exemple : <i>« Résume mon montage Cuvio. »</i><br><br>"
            "Cuvio doit rester ouvert, avec <b>Claude › Autoriser Claude à piloter "
            "Cuvio</b> coché (c'est fait). Tout reste sur ce PC.<br><br>"
            "<span style='color:#888'>Si ça ne marche pas : ouvre claude_desktop_config.json "
            "(Claude › Paramètres › Développeur › Modifier la configuration) et colle ce "
            "bloc, puis redémarre Claude.</span>")
        text.setWordWrap(True)
        layout.addWidget(text)
        block = QPlainTextEdit(config)
        block.setReadOnly(True)
        block.setMaximumHeight(150)
        layout.addWidget(block)
        result = QLabel("")
        result.setWordWrap(True)
        layout.addWidget(result)
        buttons = QDialogButtonBox()
        plug = QPushButton("Brancher Claude Desktop")
        plug.setDefault(True)
        copy = QPushButton("Copier le bloc")
        bundle_button = QPushButton("Fichier .mcpb à glisser")
        bundle_button.setToolTip("Crée Cuvio.mcpb et ouvre son dossier : glisse-le dans Claude › "
                                 "Paramètres › Extensions.")
        for button in (plug, bundle_button, copy):
            buttons.addButton(button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("Fermer")
        buttons.rejected.connect(dialog.reject)

        def plug_in() -> None:
            try:
                paths = install_into_claude_desktop()
            except (OSError, ValueError) as exc:
                result.setText(f"<b>Rien n'a été modifié</b> : {exc}. Utilise le bloc ci-dessus "
                               "ou le fichier .mcpb.")
            else:
                shown = "<br>".join(str(path) for path in paths)
                from cuvio.claude_connector.install import legacy_extensions

                old = ("<br><b>Ancienne extension CutDeck trouvée</b> : elle marche encore "
                       "(Cuvio lui répond), mais Claude aurait les outils en double. "
                       "Désinstalle-la dans Claude › Paramètres › Extensions › CutDeck."
                       if legacy_extensions() else "")
                result.setText("<b>C'est branché.</b> Quitte Claude complètement puis rouvre-le : "
                               "Paramètres › Extensions › Serveurs MCP locaux doit montrer cuvio."
                               + old + f"<br><span style='color:#888'>{shown}</span>")

        def mcpb() -> None:
            try:
                bundle = build_bundle()
                reveal(bundle)
            except OSError as exc:
                result.setText(f"<b>Fichier non créé</b> : {exc}")
                return
            result.setText("<b>Cuvio.mcpb est prêt</b> (dossier ouvert). Glisse-le dans Claude › "
                           "Paramètres › Extensions, à l'endroit « Glisser les fichiers .MCPB ou "
                           f".DXT ici ».<br><span style='color:#888'>{bundle}</span>")

        bundle_button.clicked.connect(mcpb)
        plug.clicked.connect(plug_in)
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(config))
        layout.addWidget(buttons)
        dialog.resize(620, 440)
        dialog.setModal(False)
        dialog.show()
        self._dialog = dialog
        self._plug_in = plug_in
        self._mcpb = mcpb

    EXPORT_DIRECT_KEY = "claude/export_direct"

    @property
    def export_direct(self) -> bool:
        value = self.settings.value(self.EXPORT_DIRECT_KEY, True)
        return str(value).lower() not in ("false", "0", "no")

    def toggle_export_direct(self) -> None:
        self.settings.setValue(self.EXPORT_DIRECT_KEY, not self.export_direct)
        self.window.statusBar().showMessage(
            "Claude lance l'export lui-même." if self.export_direct else
            "Claude ouvre la fenêtre d'export : tu cliques sur Exporter.", 4000)

    def edit_keys(self) -> None:
        """V0.18.6 : clés gratuites Pexels / Pixabay (photos et vidéos d'illustration)."""

        from PySide6.QtWidgets import QFormLayout, QLineEdit

        from cuvio.claude_connector.web_visuals import (
            SETTING_FREESOUND,
            SETTING_PEXELS,
            SETTING_PIXABAY,
        )

        dialog = QDialog(self.window)
        dialog.setWindowTitle("Clés des banques d'images et de sons")
        layout = QVBoxLayout(dialog)
        intro = QLabel(
            "Claude trouve déjà des photos et des vidéos libres sur <b>Openverse</b> et "
            "<b>Wikimedia Commons</b>, sans rien régler.<br>Pour beaucoup plus de "
            "<b>vidéos d'illustration</b> (B-roll), Cuvio utilise une clé <b>Pixabay</b> déjà "
            "intégrée, et une clé <b>Freesound</b> pour les sons et musiques (freesound.org/apiv2/apply : copie le « Client secret », pas le « Client id »). Tu peux les remplacer, "
            "ou ajouter une clé Pexels :"
            "<br>• Pexels : <a href='https://www.pexels.com/api/new/'>pexels.com/api/new</a><br>"
            "• Pixabay : <a href='https://pixabay.com/api/docs/'>pixabay.com/api/docs</a> "
            "(la clé est affichée une fois connecté)<br><br>"
            "<span style='color:#888'>Les clés restent sur ce PC. Claude ne les voit pas.</span>")
        intro.setOpenExternalLinks(True)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        fields = {}
        for label, setting in (("Clé Pexels", SETTING_PEXELS), ("Clé Pixabay", SETTING_PIXABAY),
                               ("Clé Freesound (sons)", SETTING_FREESOUND)):
            field = QLineEdit(str(self.settings.value(setting, "") or ""))
            field.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
            field.setPlaceholderText("clé intégrée" if setting in (SETTING_PIXABAY,
                                                                   SETTING_FREESOUND)
                                     else "facultatif")
            form.addRow(label, field)
            fields[setting] = field
        layout.addLayout(form)
        # V0.18.12 : vraie petite recherche sur chaque banque, avec la raison d'un refus.
        from cuvio.ui.claude_panel import run_bank_test

        test_result = QLabel("")
        test_result.setWordWrap(True)
        test_button = QPushButton("Tester les clés")
        test_button.setToolTip("Une recherche sur chaque banque avec les clés ci-dessus.")
        names = {SETTING_PEXELS: "pexels", SETTING_PIXABAY: "pixabay",
                 SETTING_FREESOUND: "freesound"}
        test_button.clicked.connect(lambda: run_bank_test(
            dialog, {names[s]: f.text() for s, f in fields.items()}, test_result))
        layout.addWidget(test_button)
        layout.addWidget(test_result)
        self._keys_test_label = test_result
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)

        def save() -> None:
            for setting, field in fields.items():
                self.settings.setValue(setting, field.text().strip())
            dialog.accept()
            self.window.statusBar().showMessage("Clés des banques d'images enregistrées.", 4000)

        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        dialog.resize(560, 420)
        dialog.setModal(False)
        dialog.show()
        self._keys_dialog = dialog
        self._keys_save = save
        self._keys_fields = fields

    def show_help(self) -> None:
        QMessageBox.information(
            self.window, "Que peut faire Claude ?",
            "<b>Claude lit ET monte, avec tout Cuvio</b> (onglet IA compris : autozoom, "
            "détourage, stabilisation, suivi de sujet, silences…). Chaque action de Claude est une étape "
            "« Claude : … » : Ctrl+Z l'annule. Il ne peut pas exporter ni écraser un "
            "fichier sans que tu valides.<br><br>"
            "Il analyse tes rushs (parole transcrite, silences, plans, visages, "
            "meilleurs moments), regarde leurs images, puis pose les bons passages, "
            "coupe, ajoute titres, effets, transitions, sons, mèmes, musique et "
            "sous-titres, et vérifie le résultat image par image.<br><br>"
            "<b>Nouveau (V0.18.6)</b> : il va chercher des photos et des vidéos libres de "
            "droits sur internet pour illustrer ce que tu dis, pose des cartes animées "
            "(« Pendant ce temps… », chapitres, listes, compteurs), mesure le son (voix, "
            "musique, sons), corrige seul ce que sa relecture trouve, fait la version Short "
            "9:16, traduit les sous-titres et prépare la publication (titre, description, "
            "chapitres, miniature, crédits).<br><br>"
            "Exemples à lui demander :<br>"
            "• « Importe les rushs du dossier Vlog Rome et monte un vlog de 5 min : "
            "garde les meilleurs moments, enlève les silences et les ratés. »<br>"
            "• « Fais un Short de 45 s avec le passage le plus drôle, sous-titres Hormozi. »<br>"
            "• « Ajoute un mème quand je dis “c'est raté” et un zoom punch sur la chute. »<br>"
            "• « Mets une musique calme sous le montage, baissée quand je parle. »<br>"
            "• « Illustre mon vlog de Rome avec des images du Colisée et de la fontaine de "
            "Trevi, puis fais-en un Short et prépare la miniature. »")
