import { Component, inject, OnInit, signal } from '@angular/core'
import { FormControl, FormGroup, ReactiveFormsModule } from '@angular/forms'
import { catchError, first, map, Observable, of } from 'rxjs'
import { PersonalAIUpdate } from 'src/app/data/user-profile'
import { ProfileService } from 'src/app/services/profile.service'
import { ToastService } from 'src/app/services/toast.service'

@Component({
  selector: 'pngx-personal-ai-settings',
  templateUrl: './personal-ai-settings.component.html',
  imports: [ReactiveFormsModule],
})
export class PersonalAISettingsComponent implements OnInit {
  private profileService = inject(ProfileService)
  private toastService = inject(ToastService)

  readonly profile = this.profileService.personalAI
  readonly loading = signal(true)
  // False until the form holds the saved settings. Until then its defaults
  // must not be compared with, or sent over, what the server stores.
  readonly loaded = signal(false)
  readonly saving = signal(false)
  readonly testing = signal(false)
  readonly error = signal<string>(undefined)
  readonly replaceKeyPlaceholder = $localize`:@@uslPersonalAIReplaceKey:Replace saved key`
  readonly enterKeyPlaceholder = $localize`:@@uslPersonalAIEnterKey:Enter API key`

  readonly form = new FormGroup({
    model_name: new FormControl('gemini-3.7-flash', { nonNullable: true }),
    metadata_suggestions_enabled: new FormControl(false, {
      nonNullable: true,
    }),
    document_chat_enabled: new FormControl(false, { nonNullable: true }),
    api_key: new FormControl('', { nonNullable: true }),
  })

  // The server answers with English `detail` messages. Known ones are shown
  // through $localize; an unknown message falls back to the caller's own text,
  // so no English server text reaches the French interface.
  private readonly knownErrors: Record<string, string> = {
    'Personal AI is available only to an active mapped internal user.':
      $localize`:@@uslPersonalAIErrorEligibility:Personal Gemini is available only to active internal users who sign in with their Odoo account.`,
    'Select an approved pinned Gemini model.':
      $localize`:@@uslPersonalAIErrorModel:Choose an approved Gemini model.`,
    'Enter a valid Gemini API key.':
      $localize`:@@uslPersonalAIErrorInvalidKey:Enter a valid Gemini API key.`,
    'Save a personal Gemini API key before enabling a feature.':
      $localize`:@@uslPersonalAIErrorKeyFirst:Save a personal Gemini API key before enabling a feature.`,
    'Save a Gemini API key first.':
      $localize`:@@uslPersonalAIErrorSaveKey:Save a Gemini API key first.`,
    'The configured Gemini model is unavailable for this credential.':
      $localize`:@@uslPersonalAIErrorModelUnavailable:The chosen Gemini model is not available with this key.`,
    'Gemini rejected the connection test or is unavailable.':
      $localize`:@@uslPersonalAIErrorConnection:Gemini rejected the connection test or is unavailable.`,
    'The personal AI key service is unavailable.':
      $localize`:@@uslPersonalAIErrorKeyService:The personal Gemini key service is unavailable.`,
  }

  localizedError(error: any, fallback: string): string {
    const detail = error?.error?.detail
    return (typeof detail === 'string' && this.knownErrors[detail]) || fallback
  }

  ngOnInit(): void {
    this.reload()
  }

  reload(): void {
    this.loading.set(true)
    this.loaded.set(false)
    this.error.set(undefined)
    this.profileService
      .getPersonalAI()
      .pipe(first())
      .subscribe({
        next: (profile) => {
          this.form.patchValue({
            model_name: profile.model_name,
            metadata_suggestions_enabled:
              profile.metadata_suggestions_enabled,
            document_chat_enabled: profile.document_chat_enabled,
            api_key: '',
          })
          this.loaded.set(true)
          this.loading.set(false)
        },
        error: (error) => {
          this.error.set(
            this.localizedError(error, $localize`Personal Gemini settings are unavailable.`)
          )
          this.loading.set(false)
        },
      })
  }

  // Only what differs from the saved settings; the key only when one is typed.
  private changes(): PersonalAIUpdate {
    const saved = this.profile()
    if (!this.loaded() || !saved) return {}
    const value = this.form.getRawValue()
    const update: PersonalAIUpdate = {}
    if (value.model_name !== saved.model_name)
      update.model_name = value.model_name
    if (
      value.metadata_suggestions_enabled !== saved.metadata_suggestions_enabled
    )
      update.metadata_suggestions_enabled = value.metadata_suggestions_enabled
    if (value.document_chat_enabled !== saved.document_chat_enabled)
      update.document_chat_enabled = value.document_chat_enabled
    if (value.api_key) update.api_key = value.api_key
    return update
  }

  hasChanges(): boolean {
    return Object.keys(this.changes()).length > 0
  }

  // Emits whether the settings are saved. A failure is shown in this section
  // and never passed on, because the request holds the key.
  saveChanges(): Observable<boolean> {
    this.saving.set(true)
    this.error.set(undefined)
    return this.profileService.updatePersonalAI(this.changes()).pipe(
      first(),
      map(() => {
        this.form.patchValue({ api_key: '' })
        this.saving.set(false)
        this.toastService.showInfo($localize`Personal Gemini settings saved.`)
        return true
      }),
      catchError((error) => {
        this.error.set(
          this.localizedError(
            error,
            $localize`Unable to save personal Gemini settings.`
          )
        )
        this.saving.set(false)
        return of(false)
      })
    )
  }

  save(): void {
    if (this.saving() || !this.hasChanges()) return
    this.saveChanges().subscribe()
  }

  testConnection(): void {
    this.testing.set(true)
    this.error.set(undefined)
    this.profileService
      .testPersonalAIConnection()
      .pipe(first())
      .subscribe({
        next: () => {
          this.testing.set(false)
          this.toastService.showInfo($localize`Gemini connection succeeded.`)
        },
        error: (error) => {
          this.error.set(
            this.localizedError(error, $localize`Gemini connection test failed.`)
          )
          this.testing.set(false)
        },
      })
  }

  disable(): void {
    this.saving.set(true)
    this.profileService
      .disablePersonalAI()
      .pipe(first())
      .subscribe({
        next: (profile) => {
          this.form.patchValue({
            metadata_suggestions_enabled:
              profile.metadata_suggestions_enabled,
            document_chat_enabled: profile.document_chat_enabled,
          })
          this.saving.set(false)
          this.toastService.showInfo($localize`Personal Gemini features disabled.`)
        },
        error: (error) => {
          this.error.set(
            this.localizedError(error, $localize`Unable to disable personal Gemini features.`)
          )
          this.saving.set(false)
        },
      })
  }

  deleteCredential(): void {
    if (
      !window.confirm(
        $localize`Delete your encrypted Gemini API key and disable both features?`
      )
    )
      return
    this.saving.set(true)
    this.profileService
      .deletePersonalAICredential()
      .pipe(first())
      .subscribe({
        next: (profile) => {
          this.form.patchValue({
            metadata_suggestions_enabled:
              profile.metadata_suggestions_enabled,
            document_chat_enabled: profile.document_chat_enabled,
            api_key: '',
          })
          this.saving.set(false)
          this.toastService.showInfo($localize`Personal Gemini API key deleted.`)
        },
        error: (error) => {
          this.error.set(
            this.localizedError(error, $localize`Unable to delete the personal Gemini API key.`)
          )
          this.saving.set(false)
        },
      })
  }
}
