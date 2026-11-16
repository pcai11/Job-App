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
export type MatchResult = Schemas['MatchResult']
export type QualificationAssessment = Schemas['QualificationAssessment']
export type QualificationStatus = Schemas['QualificationStatus']
export type QualificationKind = Schemas['QualificationKind']
export type CandidateProfile = Schemas['CandidateProfile']
export type JobPreferences = Schemas['JobPreferences']

export type OpenApplicationResponse = Schemas['OpenApplicationResponse']

export type DiscoveryRunRequest = Schemas['DiscoveryRunRequest']
export type DiscoveryRunResponse = Schemas['DiscoveryRunResponse']
export type DiscoveryAddedJob = Schemas['DiscoveryAddedJob']
export type ReviewFlag = Schemas['ReviewFlag']

/** `/api/health` is declared as a free-form object in the backend schema. */
export interface Health {
  status: string
  openai_configured: boolean
}
