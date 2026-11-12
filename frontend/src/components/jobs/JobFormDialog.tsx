import { LoaderCircle } from 'lucide-react'
import { useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError } from '@/api/client'
import { useCreateJob, useUpdateJob } from '@/api/queries'
import type { JobDetail } from '@/api/types'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { JobForm } from './JobForm'
import {
  EMPTY_JOB_FORM,
  toJobCreate,
  toJobUpdate,
  validateJobForm,
  valuesFromJob,
} from './jobFormModel'
import type { EditableJob, JobFormErrors, JobFormField, JobFormValues } from './jobFormModel'

interface JobFormDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The job to edit; omit to add a new job. */
  job?: EditableJob | null
  /** Called with the saved job after a successful create or edit. */
  onSaved?: (job: JobDetail) => void
}

/** Add/edit dialog. The body mounts only while open, so each open starts fresh. */
export function JobFormDialog({ open, onOpenChange, job, onSaved }: JobFormDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-2xl">
        <JobFormDialogBody job={job ?? null} onClose={() => onOpenChange(false)} onSaved={onSaved} />
      </DialogContent>
    </Dialog>
  )
}

interface BodyProps {
  job: EditableJob | null
  onClose: () => void
  onSaved?: (job: JobDetail) => void
}

function JobFormDialogBody({ job, onClose, onSaved }: BodyProps) {
  const isEdit = job !== null
  const [values, setValues] = useState<JobFormValues>(() =>
    job ? valuesFromJob(job) : EMPTY_JOB_FORM,
  )
  const [errors, setErrors] = useState<JobFormErrors>({})
  const [formError, setFormError] = useState<string | null>(null)
  const createJob = useCreateJob()
  const updateJob = useUpdateJob()
  const pending = createJob.isPending || updateJob.isPending

  const handleChange = (field: JobFormField, value: string) => {
    setValues((current) => ({ ...current, [field]: value }))
    setErrors((current) => ({ ...current, [field]: undefined }))
  }

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    setFormError(null)

    const found = validateJobForm(values)
    if (Object.keys(found).length > 0) {
      setErrors(found)
      return
    }

    try {
      let saved: JobDetail
      if (job) {
        const update = toJobUpdate(values, job)
        if (Object.keys(update).length === 0) {
          onClose() // nothing changed; avoid a pointless request
          return
        }
        saved = await updateJob.mutateAsync({ id: job.id, update })
      } else {
        saved = await createJob.mutateAsync(toJobCreate(values))
      }
      onSaved?.(saved)
      onClose()
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        setErrors({ url: error.message }) // duplicate job URL
      } else {
        setFormError(error instanceof Error ? error.message : 'The job could not be saved.')
      }
    }
  }

  return (
    <form onSubmit={handleSubmit} noValidate className="space-y-5">
      <DialogHeader>
        <DialogTitle>{isEdit ? 'Edit job' : 'Add a job'}</DialogTitle>
        <DialogDescription>
          {isEdit
            ? 'Only the fields you change are saved.'
            : 'Save a job from a pasted description. Fields marked * are required.'}
        </DialogDescription>
      </DialogHeader>

      {formError && (
        <Alert variant="destructive">
          <AlertTitle>Couldn’t save the job</AlertTitle>
          <AlertDescription>{formError}</AlertDescription>
        </Alert>
      )}

      <JobForm
        idPrefix={isEdit ? `edit-job-${job.id}` : 'new-job'}
        values={values}
        errors={errors}
        disabled={pending}
        onChange={handleChange}
      />

      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose} disabled={pending}>
          Cancel
        </Button>
        <Button type="submit" disabled={pending}>
          {pending && <LoaderCircle className="animate-spin" data-icon="inline-start" />}
          {isEdit ? 'Save changes' : 'Add job'}
        </Button>
      </DialogFooter>
    </form>
  )
}
