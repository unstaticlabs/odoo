import { provideHttpClient, withInterceptorsFromDi } from '@angular/common/http'
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing'
import { ComponentFixture, TestBed } from '@angular/core/testing'
import { NgbActiveModal } from '@ng-bootstrap/ng-bootstrap'
import { Toast, ToastService } from 'src/app/services/toast.service'
import { environment } from 'src/environments/environment'
import { ProfileEditDialogComponent } from './profile-edit-dialog.component'

const PROFILE_URL = `${environment.apiBaseUrl}profile/`
const PERSONAL_AI_URL = `${environment.apiBaseUrl}profile/personal_ai/`
const FAKE_KEY = 'fake-key-for-tests-only'

const profile = {
  email: 'camille@example.com',
  password: '*********',
  first_name: 'Camille',
  last_name: 'Exemple',
  auth_token: 'fake-token',
  social_accounts: [],
}

const personalAI = {
  provider: 'gemini',
  approved_models: ['gemini-3.7-flash', 'gemini-3.6-flash'],
  model_name: 'gemini-3.7-flash',
  metadata_suggestions_enabled: false,
  document_chat_enabled: false,
  api_key_configured: false,
  credential_revision: 0,
  last_tested_at: null,
  privacy_disclosure: '',
}

describe('ProfileEditDialogComponent with the personal Gemini section', () => {
  let fixture: ComponentFixture<ProfileEditDialogComponent>
  let http: HttpTestingController
  let close: jest.SpyInstance
  let toasts: Toast[]

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [ProfileEditDialogComponent],
      providers: [
        NgbActiveModal,
        provideHttpClient(withInterceptorsFromDi()),
        provideHttpClientTesting(),
      ],
    })
    http = TestBed.inject(HttpTestingController)
    toasts = []
    TestBed.inject(ToastService).showToast.subscribe((toast) =>
      toasts.push(toast)
    )
    close = jest.spyOn(TestBed.inject(NgbActiveModal), 'close')
    fixture = TestBed.createComponent(ProfileEditDialogComponent)
    fixture.detectChanges()
    http.expectOne(PROFILE_URL).flush(profile)
    http
      .expectOne(`${environment.apiBaseUrl}profile/social_account_providers/`)
      .flush([])
  })

  afterEach(() => http.verify())

  const element = <T extends HTMLElement>(selector: string): T =>
    fixture.nativeElement.querySelector(selector)

  const loadPersonalAI = (state = personalAI) => {
    http.expectOne(PERSONAL_AI_URL).flush(state)
    fixture.detectChanges()
  }

  const typeKey = (value = FAKE_KEY) => {
    const input = element<HTMLInputElement>('#personal-gemini-key')
    input.value = value
    input.dispatchEvent(new Event('input'))
    fixture.detectChanges()
  }

  // The browser submits the form the same way for Enter in a field and for
  // the main button.
  const submit = () => {
    element('form').dispatchEvent(new Event('submit'))
    fixture.detectChanges()
  }

  const shown = () => toasts.map((toast) => toast.content)

  it('saves the typed key before the profile, then closes', () => {
    loadPersonalAI()
    typeKey()
    submit()

    const update = http.expectOne(PERSONAL_AI_URL)
    expect(update.request.method).toBe('PATCH')
    expect(update.request.body).toEqual({ api_key: FAKE_KEY })
    expect(close).not.toHaveBeenCalled()
    update.flush({ ...personalAI, api_key_configured: true })

    http.expectOne(PROFILE_URL).flush(profile)
    expect(close).toHaveBeenCalledTimes(1)
    expect(shown()).toContain('Personal Gemini settings saved.')
    expect(shown()).toContain('Profile updated successfully')
    expect(JSON.stringify(toasts)).not.toContain(FAKE_KEY)
  })

  it('sends no Gemini request when the section did not change', () => {
    loadPersonalAI({ ...personalAI, api_key_configured: true })
    submit()

    http.expectOne(PROFILE_URL).flush(profile)
    expect(close).toHaveBeenCalledTimes(1)
  })

  it('does not wait for a Gemini section that is still loading', () => {
    submit()

    http.expectOne(PROFILE_URL).flush(profile)
    expect(close).toHaveBeenCalledTimes(1)
    http.expectOne(PERSONAL_AI_URL)
  })

  it('stays open, keeps the key and saves nothing else when Gemini fails', () => {
    loadPersonalAI()
    typeKey()
    submit()
    http
      .expectOne(PERSONAL_AI_URL)
      .flush(
        { detail: 'The personal AI key service is unavailable.' },
        { status: 503, statusText: 'Service Unavailable' }
      )
    fixture.detectChanges()

    http.expectNone(PROFILE_URL)
    expect(close).not.toHaveBeenCalled()
    expect(element('pngx-personal-ai-settings .alert-danger').textContent).toBe(
      'The personal Gemini key service is unavailable.'
    )
    expect(shown()).toEqual([
      'Your profile was not saved. Correct or undo the changes under Personal Gemini, then save again.',
    ])
    expect(element<HTMLInputElement>('#personal-gemini-key').value).toBe(
      FAKE_KEY
    )
    expect(JSON.stringify(toasts)).not.toContain(FAKE_KEY)
    expect(
      element<HTMLButtonElement>('.modal-footer button[type=submit]').disabled
    ).toBe(false)

    // The same dialog can then be saved.
    submit()
    http
      .expectOne(PERSONAL_AI_URL)
      .flush({ ...personalAI, api_key_configured: true })
    http.expectOne(PROFILE_URL).flush(profile)
    expect(close).toHaveBeenCalledTimes(1)
  })

  it('does not send the key again when only the profile failed', () => {
    loadPersonalAI()
    typeKey()
    submit()
    http
      .expectOne(PERSONAL_AI_URL)
      .flush({ ...personalAI, api_key_configured: true })
    http
      .expectOne(PROFILE_URL)
      .flush({ email: ['x'] }, { status: 400, statusText: 'Bad Request' })
    fixture.detectChanges()
    expect(close).not.toHaveBeenCalled()
    expect(shown()).not.toContain('Profile updated successfully')

    submit()
    http.expectOne(PROFILE_URL).flush(profile)
    expect(close).toHaveBeenCalledTimes(1)
  })

  it('ignores a second submit while the key is saved', () => {
    loadPersonalAI()
    typeKey()
    submit()
    submit()

    const update = http.expectOne(PERSONAL_AI_URL)
    expect(
      element<HTMLButtonElement>('.modal-footer button[type=submit]').disabled
    ).toBe(true)
    update.flush({ ...personalAI, api_key_configured: true })
    http.expectOne(PROFILE_URL).flush(profile)
    expect(close).toHaveBeenCalledTimes(1)
  })

  it('blocks the main button while the section saves on its own', () => {
    loadPersonalAI()
    typeKey()
    element('pngx-personal-ai-settings .btn-primary').click()
    fixture.detectChanges()
    expect(
      element<HTMLButtonElement>('.modal-footer button[type=submit]').disabled
    ).toBe(true)
    submit()

    http
      .expectOne(PERSONAL_AI_URL)
      .flush({ ...personalAI, api_key_configured: true })
    fixture.detectChanges()
    http.expectNone(PROFILE_URL)
    expect(close).not.toHaveBeenCalled()
  })
})
