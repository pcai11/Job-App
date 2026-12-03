/**
 * Frontend aliases for the backend's schemas.
 *
 * Everything here is derived from `schema.d.ts`, which is generated from the
 * FastAPI OpenAPI document (`npm run gen:api` with the backend running). Do not
 * hand-write models that duplicate the API; add an alias here instead.
 */
import type { components } from './schema'

type Schemas = components['schemas']

export type ApplicationStatus = Schemas['ApplicationStatus']
export type RecommendationCategory = Schemas['RecommendationCategory']

export type Overview = Schemas['Overview']
export type OverviewJob = Schemas['OverviewJob']
export type JobSummary = Schemas['JobSummary']
export type JobDetail = Schemas['JobDetail']
export type JobCreate = Schemas['JobCreate']
export type JobUpdate = Schemas['JobUpdate']
export type StatusUpdate = Schemas['StatusUpdate']
export type MarkAppliedRequest = Schemas['MarkAppliedRequest']
export type MatchResult = Schemas['MatchResult']
export type QualificationAssessment = Schemas['QualificationAssessment']
export type QualificationStatus = Schemas['QualificationStatus']
export type QualificationKind = Schemas['QualificationKind']
export type CandidateProfile = Schemas['CandidateProfile']
export type JobPreferences = Schemas['JobPreferences']

export type OpenApplicationResponse = Schemas['OpenApplicationResponse']
export type ApplicationInspection = Schemas['ApplicationInspection']
export type FormField = Schemas['FormField']
export type FieldOption = Schemas['FieldOption']
export type FieldType = FormField['type']

export type ApplicationAnswer = Schemas['ApplicationAnswer']
export type ApplicationReview = Schemas['ApplicationReview']
export type AnswerUpdate = Schemas['AnswerUpdate']
export type AnswerStatus = ApplicationAnswer['status']
export type AnswerSource = ApplicationAnswer['source']

export type AutofillRequest = Schemas['AutofillRequest']
export type AutofillResult = Schemas['AutofillResult']
export type AutofillFieldResult = Schemas['AutofillFieldResult']

export type UploadPlan = Schemas['UploadPlan']
export type UploadFieldInfo = Schemas['UploadFieldInfo']
export type UploadRequest = Schemas['UploadRequest']
export type UploadResult = Schemas['UploadResult']
export type ResumeInfo = Schemas['ResumeInfo']
export type ResumeProblem = Schemas['ResumeProblem']

export type ReadinessReport = Schemas['ReadinessReport']
export type FieldValidation = Schemas['FieldValidation']
export type ReadinessCounts = Schemas['ReadinessCounts']

export type WorkflowStatus = Schemas['WorkflowStatus']
export type WorkflowStep = Schemas['WorkflowStep']
export type FinalReview = Schemas['FinalReview']
export type NextControlInfo = Schemas['NextControlInfo']
export type AdvanceRequest = Schemas['AdvanceRequest']
export type AdvanceResponse = Schemas['AdvanceResponse']

export type DiscoveryRunRequest = Schemas['DiscoveryRunRequest']
export type DiscoveryRunResponse = Schemas['DiscoveryRunResponse']
export type BuiltInCheck = Schemas['BuiltInCheck']
export type BuiltInImport = Schemas['BuiltInImport']
export type DiscoveryHealthResponse = Schemas['DiscoveryHealthResponse']
export type DiscoverySourceHealth = Schemas['DiscoverySourceHealth']
export type DiscoverySourceCounts = Schemas['DiscoverySourceCounts']
export type DiscoveryBoardRun = Schemas['DiscoveryBoardRun']
export type DiscoveryAddedJob = Schemas['DiscoveryAddedJob']
export type ReviewFlag = Schemas['ReviewFlag']

/** `/api/health` is declared as a free-form object in the backend schema. */
export interface Health {
  status: string
  openai_configured: boolean
}
