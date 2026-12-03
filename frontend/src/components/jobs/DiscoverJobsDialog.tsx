import { FlaskConical, LoaderCircle, TriangleAlert } from 'lucide-react'
import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { useRunDiscovery } from '@/api/queries'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { TONE_CLASSES } from '@/lib/domain'
import { SOURCE_LABELS, buildDiscoveryRequest } from '@/lib/discovery'
import type { DiscoverySource } from '@/lib/discovery'
import { cn } from '@/lib/utils'
import { BuiltInImport } from './BuiltInImport'
import { DiscoveryResult } from './DiscoveryResult'
import { SourceHealth } from './SourceHealth'

interface DiscoverJobsDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

type Run = ReturnType<typeof useRunDiscovery>

/**
 * Runs job discovery. The dialog is a dry run unless the user unticks "Dry run" and
 * then confirms on a separate step; it can't be closed while a run is in progress.
 */
export function DiscoverJobsDialog({ open, onOpenChange }: DiscoverJobsDialogProps) {
  const run = useRunDiscovery()
  const { reset } = run

  // Each time the dialog opens, forget the previous run's result or error.
  useEffect(() => {
    if (open) reset()
  }, [open, reset])

  return (
    <Dialog open={open} onOpenChange={(next) => !(run.isPending && !next) && onOpenChange(next)}>
      <DialogContent
        className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-2xl"
        showCloseButton={!run.isPending}
      >
        <DiscoverBody run={run} onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  )
}

function DiscoverBody({ run, onClose }: { run: Run; onClose: () => void }) {
  // State lives here, so it starts fresh (dry run on, nothing confirmed) on every open.
  const [source, setSource] = useState<DiscoverySource>('greenhouse')
  const [board, setBoard] = useState('')
  const [site, setSite] = useState('')
  const [dryRun, setDryRun] = useState(true)
  const [confirming, setConfirming] = useState(false)

  const scope =
    source === 'all'
      ? 'every configured Greenhouse board, Lever site and Ashby board'
      : source === 'lever'
        ? site.trim()
          ? `the Lever site “${site.trim()}”`
          : 'all configured Lever sites'
        : board.trim()
          ? `the board “${board.trim()}”`
          : source === 'ashby'
            ? 'all configured Ashby boards'
            : 'all configured boards'

  const submit = (confirmedSave: boolean) => {
    if (run.isPending) return // never start a second run
    run.mutate(buildDiscoveryRequest({ source, board, site, dryRun, confirmedSave }))
  }

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault()
    if (dryRun) submit(false)
    else setConfirming(true) // saving needs a second, explicit confirmation
  }

  if (run.isPending) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>{dryRun ? 'Running dry run…' : 'Running and saving…'}</DialogTitle>
          <DialogDescription>
            Checking {scope}. This can take a minute or more when there are many boards; keep this
            window open.
          </DialogDescription>
        </DialogHeader>
        <div role="status" className="flex items-center gap-3 rounded-lg border p-4 text-sm">
          <LoaderCircle className="size-5 animate-spin text-muted-foreground" aria-hidden />
          {dryRun ? 'Nothing will be saved.' : 'Matching jobs are being saved.'}
        </div>
      </>
    )
  }

  if (run.data) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>{run.data.dry_run ? 'Dry run results' : 'Discovery results'}</DialogTitle>
          <DialogDescription>
            {run.data.boards.length === 1
              ? `Checked: ${run.data.boards[0]}`
              : `${run.data.boards.length} boards / sites checked`}
          </DialogDescription>
        </DialogHeader>
        <DiscoveryResult result={run.data} onNavigate={onClose} />
        <DialogFooter>
          <Button
            variant="outline"
            onClick={() => {
              setDryRun(true) // a repeat run starts safe again
              setConfirming(false)
              run.reset()
            }}
          >
            Run again
          </Button>
          <Button onClick={onClose}>Done</Button>
        </DialogFooter>
      </>
    )
  }

  const errorAlert = run.isError && (
    <Alert variant="destructive">
      <AlertTitle>Discovery couldn’t run</AlertTitle>
      <AlertDescription>{run.error.message}</AlertDescription>
    </Alert>
  )

  if (confirming) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>Save discovered jobs?</DialogTitle>
          <DialogDescription>Please confirm before anything is saved.</DialogDescription>
        </DialogHeader>
        {errorAlert}
        <Alert className={cn(TONE_CLASSES.warning)}>
          <TriangleAlert aria-hidden />
          <AlertTitle>This will save jobs to your database</AlertTitle>
          <AlertDescription className="text-current/80">
            Jobs found on {scope} that match your preferences will be added with the status
            Discovered. Jobs you already have are skipped, never changed. If you only want a
            preview, go back and keep the dry run on.
          </AlertDescription>
        </Alert>
        <DialogFooter>
          <Button variant="outline" onClick={() => setConfirming(false)}>
            Back
          </Button>
          <Button onClick={() => submit(true)}>Save discovered jobs</Button>
        </DialogFooter>
      </>
    )
  }

  return (
    <div className="space-y-5">
    <form onSubmit={handleSubmit} className="space-y-5">
      <DialogHeader>
        <DialogTitle>Discover jobs</DialogTitle>
        <DialogDescription>
          Look for software engineering jobs on Greenhouse boards, Lever sites and Ashby boards that
          match your preferences.
        </DialogDescription>
      </DialogHeader>
      {errorAlert}

      <SourceHealth />

      <fieldset className="space-y-1.5">
        <legend className="text-sm font-medium">Source</legend>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {(Object.keys(SOURCE_LABELS) as DiscoverySource[]).map((option) => (
            <label key={option} className="flex items-center gap-2 text-sm">
              <input
                type="radio"
                name="discover-source"
                value={option}
                checked={source === option}
                onChange={() => setSource(option)}
              />
              {SOURCE_LABELS[option]}
            </label>
          ))}
        </div>
      </fieldset>

      {(source === 'greenhouse' || source === 'ashby') && (
        <div className="space-y-1.5">
          <Label htmlFor="discover-board">
            {source === 'ashby' ? 'Ashby board name (optional)' : 'Board token (optional)'}
          </Label>
          <Input
            id="discover-board"
            value={board}
            onChange={(event) => setBoard(event.target.value)}
            placeholder={source === 'ashby' ? 'the name in jobs.ashbyhq.com/<name>' : 'e.g. figma'}
            autoComplete="off"
            aria-describedby="discover-board-hint"
          />
          <p id="discover-board-hint" className="text-xs text-muted-foreground">
            {source === 'ashby' ? (
              <>
                Leave empty to check every board listed under <code>ashby</code> in{' '}
                <code>config/discovery.json</code>.
              </>
            ) : (
              <>Leave empty to check every board in <code>config/discovery.json</code>.</>
            )}
          </p>
        </div>
      )}
      {source === 'lever' && (
        <div className="space-y-1.5">
          <Label htmlFor="discover-site">Lever site name (optional)</Label>
          <Input
            id="discover-site"
            value={site}
            onChange={(event) => setSite(event.target.value)}
            placeholder="the name in jobs.lever.co/<name>"
            autoComplete="off"
            aria-describedby="discover-site-hint"
          />
          <p id="discover-site-hint" className="text-xs text-muted-foreground">
            Leave empty to check every site listed under <code>lever</code> in{' '}
            <code>config/discovery.json</code>.
          </p>
        </div>
      )}
      {source === 'all' && (
        <p className="text-xs text-muted-foreground">
          Checks every Greenhouse board, Lever site and Ashby board listed in{' '}
          <code>config/discovery.json</code>.
        </p>
      )}

      <div className="flex items-start gap-3 rounded-lg border p-3">
        <Checkbox
          id="discover-dry-run"
          checked={dryRun}
          onCheckedChange={(checked) => setDryRun(checked === true)}
          className="mt-0.5"
        />
        <div className="space-y-1">
          <Label htmlFor="discover-dry-run">Dry run (preview only)</Label>
          <p className="text-xs text-muted-foreground">
            Fetch and filter jobs but save nothing. Untick to save what is found.
          </p>
        </div>
      </div>

      {dryRun ? (
        <Alert className={cn(TONE_CLASSES.info)}>
          <FlaskConical aria-hidden />
          <AlertTitle>Dry run: nothing will be saved</AlertTitle>
        </Alert>
      ) : (
        <Alert className={cn(TONE_CLASSES.warning)}>
          <TriangleAlert aria-hidden />
          <AlertTitle>Real run: matching jobs will be saved</AlertTitle>
          <AlertDescription className="text-current/80">
            You’ll be asked to confirm on the next step.
          </AlertDescription>
        </Alert>
      )}

      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose}>
          Cancel
        </Button>
        {dryRun ? (
          <Button type="submit">Run dry run</Button>
        ) : (
          <Button type="submit" variant="outline" className={TONE_CLASSES.warning}>
            Review and save…
          </Button>
        )}
      </DialogFooter>
    </form>
    <BuiltInImport onNavigate={onClose} />
    </div>
  )
}
