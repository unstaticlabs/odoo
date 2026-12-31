"""Apply the USL personal-AI UI to the exact Paperless v3.6.3 frontend."""

import sys
from hashlib import sha256
from pathlib import Path

SOURCE_ROOT = Path(sys.argv[1]).resolve()
MISMATCH_MESSAGE = "Paperless v3.6.3 frontend is incompatible with the USL overlay"


def patch_file(
    relative_path: str,
    expected_sha256: str,
    replacements: tuple[tuple[str, str], ...],
) -> None:
    path = SOURCE_ROOT / relative_path
    source_bytes = path.read_bytes()
    actual_hash = sha256(source_bytes).hexdigest()
    if actual_hash != expected_sha256:
        raise RuntimeError(
            f"{MISMATCH_MESSAGE}: {relative_path} "
            f"({actual_hash} != {expected_sha256})",
        )
    source = source_bytes.decode("utf-8")
    for anchor, replacement in replacements:
        if source.count(anchor) != 1:
            raise RuntimeError(f"{MISMATCH_MESSAGE}: {relative_path} anchor")
        source = source.replace(anchor, replacement, 1)
    path.write_text(source, encoding="utf-8")


patch_file(
    "src/app/data/user-profile.ts",
    "569a74b733e98af0cf431f2e2c37acc061444367f0e06151e0e69f93422bcded",
    (
        (
            "export interface PaperlessUserProfile {\n",
            """export interface PersonalAIProfile {
  provider: 'gemini'
  approved_models: string[]
  model_name: string
  metadata_suggestions_enabled: boolean
  document_chat_enabled: boolean
  api_key_configured: boolean
  credential_revision: number
  last_tested_at?: string
  privacy_disclosure: string
}

export interface PersonalAIUpdate {
  provider?: 'gemini'
  model_name?: string
  metadata_suggestions_enabled?: boolean
  document_chat_enabled?: boolean
  api_key?: string
}

export interface PaperlessUserProfile {
""",
        ),
    ),
)

patch_file(
    "src/app/services/profile.service.ts",
    "b3c02747f42ec5965a19fdca5b3728caf493acf7c6f874dd10d9b072ca8a4d71",
    (
        (
            "import { Injectable, inject } from '@angular/core'\n",
            "import { Injectable, inject, signal } from '@angular/core'\n",
        ),
        ("import { Observable } from 'rxjs'\n", "import { Observable, tap } from 'rxjs'\n"),
        (
            """  PaperlessUserProfile,
  SocialAccountProvider,
""",
            """  PaperlessUserProfile,
  PersonalAIProfile,
  PersonalAIUpdate,
  SocialAccountProvider,
""",
        ),
        (
            """  private endpoint = 'profile'

  get(): Observable<PaperlessUserProfile> {
""",
            """  private endpoint = 'profile'

  readonly personalAI = signal<PersonalAIProfile>(undefined)

  get(): Observable<PaperlessUserProfile> {
""",
        ),
        (
            """  deactivateTotp(): Observable<boolean> {
    return this.http.delete<boolean>(
      `${environment.apiBaseUrl}${this.endpoint}/totp/`,
      {}
    )
  }
}
""",
            """  deactivateTotp(): Observable<boolean> {
    return this.http.delete<boolean>(
      `${environment.apiBaseUrl}${this.endpoint}/totp/`,
      {}
    )
  }

  getPersonalAI(): Observable<PersonalAIProfile> {
    return this.http
      .get<PersonalAIProfile>(
        `${environment.apiBaseUrl}${this.endpoint}/personal_ai/`
      )
      .pipe(tap((profile) => this.personalAI.set(profile)))
  }

  updatePersonalAI(update: PersonalAIUpdate): Observable<PersonalAIProfile> {
    return this.http
      .patch<PersonalAIProfile>(
        `${environment.apiBaseUrl}${this.endpoint}/personal_ai/`,
        update
      )
      .pipe(tap((profile) => this.personalAI.set(profile)))
  }

  testPersonalAIConnection(): Observable<PersonalAIProfile> {
    return this.http
      .post<PersonalAIProfile>(
        `${environment.apiBaseUrl}${this.endpoint}/personal_ai/test/`,
        {}
      )
      .pipe(tap((profile) => this.personalAI.set(profile)))
  }

  disablePersonalAI(): Observable<PersonalAIProfile> {
    return this.http
      .post<PersonalAIProfile>(
        `${environment.apiBaseUrl}${this.endpoint}/personal_ai/disable/`,
        {}
      )
      .pipe(tap((profile) => this.personalAI.set(profile)))
  }

  deletePersonalAICredential(): Observable<PersonalAIProfile> {
    return this.http
      .delete<PersonalAIProfile>(
        `${environment.apiBaseUrl}${this.endpoint}/personal_ai/`
      )
      .pipe(tap((profile) => this.personalAI.set(profile)))
  }
}
""",
        ),
    ),
)

patch_file(
    "src/app/components/common/profile-edit-dialog/profile-edit-dialog.component.ts",
    "6333beb03c62d65e6314c12eaf9781c6156ece13c484683e87b4c49db9f60a3c",
    (
        (
            """import { PasswordComponent } from '../input/password/password.component'
import { TextComponent } from '../input/text/text.component'
""",
            """import { PasswordComponent } from '../input/password/password.component'
import { TextComponent } from '../input/text/text.component'
import { PersonalAISettingsComponent } from '../personal-ai-settings/personal-ai-settings.component'
""",
        ),
        (
            """    BootstrapIconComponent,
  ],
})
""",
            """    BootstrapIconComponent,
    PersonalAISettingsComponent,
  ],
})
""",
        ),
        (
            "import { Component, OnInit, inject, signal } from '@angular/core'\n",
            "import { Component, OnInit, inject, signal, viewChild } from '@angular/core'\n",
        ),
        (
            """  readonly networkActive = signal(false)
""",
            """  private readonly personalAISettings = viewChild(PersonalAISettingsComponent)

  readonly networkActive = signal(false)
""",
        ),
        (
            """  save(): void {
    const passwordChanged =
""",
            """  // USL: the personal Gemini section belongs to this form, so Enter and the
  // main button save it too. It goes first: a new password ends the session,
  // and a failure must keep the dialog open before anything reports success.
  save(): void {
    const personalAI = this.personalAISettings()
    if (personalAI?.saving()) return
    if (!personalAI?.hasChanges()) {
      this.saveProfile()
      return
    }
    this.networkActive.set(true)
    personalAI
      .saveChanges()
      .pipe(takeUntil(this.unsubscribeNotifier))
      .subscribe((saved) => {
        if (saved) {
          this.saveProfile()
          return
        }
        this.networkActive.set(false)
        this.toastService.showError(
          $localize`:@@uslPersonalAIProfileNotSaved:Your profile was not saved. Correct or undo the changes under Personal Gemini, then save again.`
        )
      })
  }

  private saveProfile(): void {
    const passwordChanged =
""",
        ),
    ),
)

patch_file(
    "src/app/components/common/profile-edit-dialog/profile-edit-dialog.component.html",
    "e66092a61d983fc0f082bf0cd55935f490a13d1f9499944c4d70e9824ea831e2",
    (
        (
            """      </div>
    </div>
    </div>
    <div class="modal-footer">
""",
            """      </div>
    </div>
    <pngx-personal-ai-settings #personalAI></pngx-personal-ai-settings>
    </div>
    <div class="modal-footer">
""",
        ),
        (
            '[disabled]="networkActive() || saveDisabled">Save</button>',
            '[disabled]="networkActive() || saveDisabled || personalAI.saving()">Save</button>',
        ),
    ),
)

patch_file(
    "src/app/components/app-frame/app-frame.component.ts",
    "421895c7a125cbe3c13862111af5be5c83e4f2168517b393555d9ee874b51e9e",
    (
        (
            """import { OpenDocumentsService } from 'src/app/services/open-documents.service'
import {
""",
            """import { OpenDocumentsService } from 'src/app/services/open-documents.service'
import { ProfileService } from 'src/app/services/profile.service'
import {
""",
        ),
        (
            """  private djangoMessagesService = inject(DjangoMessagesService)
""",
            """  private djangoMessagesService = inject(DjangoMessagesService)
  private profileService = inject(ProfileService)
""",
        ),
        (
            """    this.lastScrollY = window.scrollY
    this.detectClassicScrollbars()
""",
            """    this.lastScrollY = window.scrollY
    this.detectClassicScrollbars()
    this.profileService.getPersonalAI().subscribe({ error: () => undefined })
""",
        ),
        (
            """  get aiEnabled(): boolean {
    return this.aiEnabledSetting()
  }
""",
            """  get aiEnabled(): boolean {
    return (
      this.aiEnabledSetting() &&
      Boolean(this.profileService.personalAI()?.document_chat_enabled)
    )
  }
""",
        ),
    ),
)

patch_file(
    "src/app/components/document-detail/document-detail.component.ts",
    "427803bfb166b8c7b3d55278521d6f86ad39524991a697619343354c10f13ad3",
    (
        (
            """import { OpenDocumentsService } from 'src/app/services/open-documents.service'
import {
""",
            """import { OpenDocumentsService } from 'src/app/services/open-documents.service'
import { ProfileService } from 'src/app/services/profile.service'
import {
""",
        ),
        (
            """  private settings = inject(SettingsService)
  private storagePathService = inject(StoragePathService)
""",
            """  private settings = inject(SettingsService)
  private profileService = inject(ProfileService)
  private storagePathService = inject(StoragePathService)
""",
        ),
        (
            """  get aiEnabled(): boolean {
    return this.aiEnabledSetting()
  }
""",
            """  get aiEnabled(): boolean {
    return (
      this.aiEnabledSetting() &&
      Boolean(
        this.profileService.personalAI()?.metadata_suggestions_enabled
      )
    )
  }
""",
        ),
    ),
)

patch_file(
    "src/app/components/common/edit-dialog/workflow-edit-dialog/workflow-edit-dialog.component.ts",
    "4dc972ca7cadecb650dedb67ab07a53f6302ddfcea3aa79518afa4ddacae9263",
    (
        (
            """    const aiSuggestionsUsable =
      this.aiEnabledSetting() &&
""",
            """    // USL: a workflow has no initiating person, so it never generates with
    // a personal Gemini key. The API refuses this action type as well.
    const aiSuggestionsUsable =
      false &&
      this.aiEnabledSetting() &&
""",
        ),
    ),
)

patch_file(
    "src/app/data/paperless-config.ts",
    "e401c0afc71ece9c0336057a5658227530dd8f425d2078cbad356774fd770200",
    (
        (
            """  {
    key: 'llm_backend',
    title: $localize`LLM Backend`,
    type: ConfigOptionType.Select,
    choices: mapToItems(LLMBackendConfig),
    config_key: 'PAPERLESS_AI_LLM_BACKEND',
    category: ConfigCategory.AI,
  },
  {
    key: 'llm_model',
    title: $localize`LLM Model`,
    type: ConfigOptionType.String,
    config_key: 'PAPERLESS_AI_LLM_MODEL',
    category: ConfigCategory.AI,
  },
  {
    key: 'llm_api_key',
    title: $localize`LLM API Key`,
    type: ConfigOptionType.Password,
    config_key: 'PAPERLESS_AI_LLM_API_KEY',
    category: ConfigCategory.AI,
  },
  {
    key: 'llm_endpoint',
    title: $localize`LLM Endpoint`,
    type: ConfigOptionType.String,
    config_key: 'PAPERLESS_AI_LLM_ENDPOINT',
    category: ConfigCategory.AI,
  },
  {
    key: 'llm_output_language',
    title: $localize`LLM Output Language`,
    type: ConfigOptionType.String,
    config_key: 'PAPERLESS_AI_LLM_OUTPUT_LANGUAGE',
    category: ConfigCategory.AI,
    note: $localize`Language to use for generated AI suggestions. When unset, AI suggestions use the user's display language if explicitly set.`,
  },
  {
    key: 'llm_request_timeout',
    title: $localize`LLM Request Timeout`,
    type: ConfigOptionType.Number,
    config_key: 'PAPERLESS_AI_LLM_REQUEST_TIMEOUT',
    category: ConfigCategory.AI,
    note: $localize`Timeout in seconds for LLM requests.`,
  },
""",
            "",
        ),
    ),
)

patch_file(
    "src/locale/messages.fr_FR.xlf",
    "d13a62169b48ee952f89354ee964ba407623f9fd15dccb267a1a7b183e740942",
    (
        (
            """    </body>
""",
            """      <trans-unit id="7482972695398722944" datatype="html" approved="yes">
        <source>Personal Gemini settings are unavailable.</source>
        <target state="final">Les paramètres Gemini personnels sont indisponibles.</target>
      </trans-unit>
      <trans-unit id="8623869322170608605" datatype="html" approved="yes">
        <source>Personal Gemini settings saved.</source>
        <target state="final">Les paramètres Gemini personnels ont été enregistrés.</target>
      </trans-unit>
      <trans-unit id="374516605659584783" datatype="html" approved="yes">
        <source>Unable to save personal Gemini settings.</source>
        <target state="final">Impossible d’enregistrer les paramètres Gemini personnels.</target>
      </trans-unit>
      <trans-unit id="2757633245859325800" datatype="html" approved="yes">
        <source>Gemini connection succeeded.</source>
        <target state="final">Connexion à Gemini réussie.</target>
      </trans-unit>
      <trans-unit id="8345626904316780407" datatype="html" approved="yes">
        <source>Gemini connection test failed.</source>
        <target state="final">Échec du test de connexion à Gemini.</target>
      </trans-unit>
      <trans-unit id="830994774159658182" datatype="html" approved="yes">
        <source>Personal Gemini features disabled.</source>
        <target state="final">Les fonctionnalités Gemini personnelles ont été désactivées.</target>
      </trans-unit>
      <trans-unit id="8159939329026313032" datatype="html" approved="yes">
        <source>Unable to disable personal Gemini features.</source>
        <target state="final">Impossible de désactiver les fonctionnalités Gemini personnelles.</target>
      </trans-unit>
      <trans-unit id="1343634662923761920" datatype="html" approved="yes">
        <source>Delete your encrypted Gemini API key and disable both features?</source>
        <target state="final">Supprimer votre clé API Gemini chiffrée et désactiver les deux fonctionnalités ?</target>
      </trans-unit>
      <trans-unit id="5067522747890707734" datatype="html" approved="yes">
        <source>Personal Gemini API key deleted.</source>
        <target state="final">La clé API Gemini personnelle a été supprimée.</target>
      </trans-unit>
      <trans-unit id="8681384018180566285" datatype="html" approved="yes">
        <source>Unable to delete the personal Gemini API key.</source>
        <target state="final">Impossible de supprimer la clé API Gemini personnelle.</target>
      </trans-unit>
      <trans-unit id="7588353546795719811" datatype="html" approved="yes">
        <source>Personal Gemini</source>
        <target state="final">Gemini personnel</target>
      </trans-unit>
      <trans-unit id="8232773653071363045" datatype="html" approved="yes">
        <source>Provider</source>
        <target state="final">Fournisseur</target>
      </trans-unit>
      <trans-unit id="7671866193012676261" datatype="html" approved="yes">
        <source>The endpoint is fixed by USL.</source>
        <target state="final">Le point de terminaison est défini par USL.</target>
      </trans-unit>
      <trans-unit id="4446521625317546576" datatype="html" approved="yes">
        <source>Approved model</source>
        <target state="final">Modèle approuvé</target>
      </trans-unit>
      <trans-unit id="4284857355651085878" datatype="html" approved="yes">
        <source>Gemini API key</source>
        <target state="final">Clé API Gemini</target>
      </trans-unit>
      <trans-unit id="5479473557490819047" datatype="html" approved="yes">
        <source>The saved key is never displayed again.</source>
        <target state="final">La clé enregistrée n’est jamais réaffichée.</target>
      </trans-unit>
      <trans-unit id="7663910147564225730" datatype="html" approved="yes">
        <source> Gemini metadata suggestions </source>
        <target state="final"> Suggestions de métadonnées Gemini </target>
      </trans-unit>
      <trans-unit id="1406650357978529350" datatype="html" approved="yes">
        <source> Gemini document chat </source>
        <target state="final"> Discussion Gemini sur les documents </target>
      </trans-unit>
      <trans-unit id="6625621357979758969" datatype="html" approved="yes">
        <source> Both features are off by default and may be enabled independently. Suggestions never apply metadata changes automatically, and chat cannot run tools or modify documents. </source>
        <target state="final"> Les deux fonctionnalités sont désactivées par défaut et peuvent être activées indépendamment. Les suggestions n’appliquent jamais automatiquement de modifications aux métadonnées, et la discussion ne peut ni exécuter d’outils ni modifier les documents. </target>
      </trans-unit>
      <trans-unit id="3500182649664900847" datatype="html" approved="yes">
        <source>Save or replace key</source>
        <target state="final">Enregistrer ou remplacer la clé</target>
      </trans-unit>
      <trans-unit id="7574483915462663728" datatype="html" approved="yes">
        <source>Test connection</source>
        <target state="final">Tester la connexion</target>
      </trans-unit>
      <trans-unit id="7787939617770110101" datatype="html" approved="yes">
        <source>Disable both</source>
        <target state="final">Tout désactiver</target>
      </trans-unit>
      <trans-unit id="7227898151862172948" datatype="html" approved="yes">
        <source>Delete API key</source>
        <target state="final">Supprimer la clé API</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIReplaceKey" datatype="html" approved="yes">
        <source>Replace saved key</source>
        <target state="final">Remplacer la clé enregistrée</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIEnterKey" datatype="html" approved="yes">
        <source>Enter API key</source>
        <target state="final">Saisir la clé API</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIPrivacyDisclosure" datatype="html" approved="yes">
        <source>When you enable a personal Gemini feature, the relevant document text, filename, metadata, and your prompt are sent to Google Gemini under your own account. Local upload, OCR, indexing, search, and MCP operations never use Gemini. Document content is untrusted data and cannot authorize actions.</source>
        <target state="final">Lorsque vous activez une fonctionnalité Gemini personnelle, le texte, le nom de fichier et les métadonnées du document concerné, ainsi que votre requête, sont envoyés à Google Gemini sous votre propre compte. Le téléversement local, l’OCR, l’indexation, la recherche et les opérations MCP n’utilisent jamais Gemini. Le contenu des documents constitue une donnée non fiable et ne peut autoriser aucune action.</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIProfileNotSaved" datatype="html" approved="yes">
        <source>Your profile was not saved. Correct or undo the changes under Personal Gemini, then save again.</source>
        <target state="final">Votre profil n’a pas été enregistré. Corrigez ou annulez les modifications sous « Gemini personnel », puis enregistrez de nouveau.</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIErrorEligibility" datatype="html" approved="yes">
        <source>Personal Gemini is available only to active internal users who sign in with their Odoo account.</source>
        <target state="final">Gemini personnel est réservé aux utilisateurs internes actifs connectés avec leur compte Odoo.</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIErrorModel" datatype="html" approved="yes">
        <source>Choose an approved Gemini model.</source>
        <target state="final">Choisissez un modèle Gemini approuvé.</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIErrorInvalidKey" datatype="html" approved="yes">
        <source>Enter a valid Gemini API key.</source>
        <target state="final">Saisissez une clé API Gemini valide.</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIErrorKeyFirst" datatype="html" approved="yes">
        <source>Save a personal Gemini API key before enabling a feature.</source>
        <target state="final">Enregistrez une clé API Gemini personnelle avant d’activer une fonctionnalité.</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIErrorSaveKey" datatype="html" approved="yes">
        <source>Save a Gemini API key first.</source>
        <target state="final">Enregistrez d’abord une clé API Gemini.</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIErrorModelUnavailable" datatype="html" approved="yes">
        <source>The chosen Gemini model is not available with this key.</source>
        <target state="final">Le modèle Gemini choisi n’est pas disponible avec cette clé.</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIErrorConnection" datatype="html" approved="yes">
        <source>Gemini rejected the connection test or is unavailable.</source>
        <target state="final">Gemini a refusé le test de connexion ou n’est pas disponible.</target>
      </trans-unit>
      <trans-unit id="uslPersonalAIErrorKeyService" datatype="html" approved="yes">
        <source>The personal Gemini key service is unavailable.</source>
        <target state="final">Le service de clés Gemini personnelles est indisponible.</target>
      </trans-unit>
    </body>
""",
        ),
    ),
)
