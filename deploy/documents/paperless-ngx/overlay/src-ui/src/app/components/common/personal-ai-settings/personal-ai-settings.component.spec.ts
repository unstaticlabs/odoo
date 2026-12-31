import { ComponentFixture, TestBed } from '@angular/core/testing'
import { provideHttpClient } from '@angular/common/http'
import { provideHttpClientTesting } from '@angular/common/http/testing'
import { of, throwError } from 'rxjs'
import { PersonalAIProfile } from 'src/app/data/user-profile'
import { ProfileService } from 'src/app/services/profile.service'
import { ToastService } from 'src/app/services/toast.service'
import { PersonalAISettingsComponent } from './personal-ai-settings.component'

describe('PersonalAISettingsComponent', () => {
  let fixture: ComponentFixture<PersonalAISettingsComponent>
  let profileService: ProfileService

  const profile = {
    provider: 'gemini',
    approved_models: ['gemini-3.7-flash'],
    model_name: 'gemini-3.7-flash',
    metadata_suggestions_enabled: false,
    document_chat_enabled: false,
    api_key_configured: false,
    credential_revision: 0,
    last_tested_at: null,
    privacy_disclosure: 'Documents may be sent to Gemini.',
  }

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [PersonalAISettingsComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        ProfileService,
        ToastService,
      ],
    })
    profileService = TestBed.inject(ProfileService)
    profileService.personalAI.set(profile as PersonalAIProfile)
    jest
      .spyOn(profileService, 'getPersonalAI')
      .mockReturnValue(of(profile as PersonalAIProfile))
    fixture = TestBed.createComponent(PersonalAISettingsComponent)
    fixture.detectChanges()
  })

  it('starts with both personal features disabled and never receives a key', () => {
    expect(fixture.componentInstance.form.value).toMatchObject({
      metadata_suggestions_enabled: false,
      document_chat_enabled: false,
      api_key: '',
    })
    expect(JSON.stringify(profile)).not.toContain('api_key_ciphertext')
  })

  it('sends a replacement key only from the password field and clears it', () => {
    const update = jest
      .spyOn(profileService, 'updatePersonalAI')
      .mockReturnValue(
        of({ ...profile, api_key_configured: true } as PersonalAIProfile)
      )
    fixture.componentInstance.form.patchValue({
      api_key: 'temporary-browser-value',
      metadata_suggestions_enabled: true,
    })

    fixture.componentInstance.save()

    expect(update).toHaveBeenCalledWith({
      api_key: 'temporary-browser-value',
      metadata_suggestions_enabled: true,
    })
    expect(fixture.componentInstance.form.value.api_key).toBe('')
  })

  it('sends nothing when nothing changed or a change was undone', () => {
    const component = fixture.componentInstance
    const update = jest.spyOn(profileService, 'updatePersonalAI')
    component.form.patchValue({ document_chat_enabled: true })
    expect(component.hasChanges()).toBe(true)
    component.form.patchValue({ document_chat_enabled: false })
    expect(component.hasChanges()).toBe(false)

    component.save()

    expect(update).not.toHaveBeenCalled()
  })

  it('never offers or sends its defaults when the saved settings did not load', () => {
    profileService.personalAI.set({
      ...profile,
      document_chat_enabled: true,
    } as PersonalAIProfile)
    jest
      .spyOn(profileService, 'getPersonalAI')
      .mockReturnValue(throwError(() => ({ status: 500 })))
    fixture.componentInstance.reload()
    fixture.detectChanges()

    expect(fixture.componentInstance.hasChanges()).toBe(false)
    expect(
      fixture.nativeElement.querySelector('#personal-gemini-key')
    ).toBeNull()
    expect(fixture.nativeElement.textContent).toContain(
      'Personal Gemini settings are unavailable.'
    )
  })

  it('maps known server errors to localized strings and never shows unknown English', () => {
    const component = fixture.componentInstance
    const known = {
      error: { detail: 'Save a personal Gemini API key before enabling a feature.' },
    }
    expect(component.localizedError(known, 'fallback')).toBe(
      'Save a personal Gemini API key before enabling a feature.'
    )
    const unknown = { error: { detail: 'Some new English server message.' } }
    expect(component.localizedError(unknown, 'fallback')).toBe('fallback')
    expect(component.localizedError({ error: { api_key: ['x'] } }, 'fallback')).toBe(
      'fallback'
    )
  })

  it('shows the localized ineligible message when loading is refused', () => {
    jest.spyOn(profileService, 'getPersonalAI').mockReturnValue(
      throwError(() => ({
        status: 403,
        error: {
          detail: 'Personal AI is available only to an active mapped internal user.',
        },
      }))
    )
    fixture.componentInstance.reload()
    expect(fixture.componentInstance.error()).toBe(
      fixture.componentInstance.localizedError(
        {
          error: {
            detail:
              'Personal AI is available only to an active mapped internal user.',
          },
        },
        ''
      )
    )
    expect(fixture.componentInstance.error()).not.toContain('mapped internal')
  })
})
