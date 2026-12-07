import { CommonModule } from '@angular/common';
import { HttpClient, HttpErrorResponse, HttpHeaders, HttpParams } from '@angular/common/http';
import { Component, HostListener, OnDestroy, OnInit, CUSTOM_ELEMENTS_SCHEMA } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { firstValueFrom } from 'rxjs';
import { MarkdownPipe } from './markdown.pipe';
import { WorkspaceHubComponent, WorkspaceModule } from './v2/workspace-hub.component';
import { FloatingWorkbenchComponent } from './v2/floating-workbench.component';

interface BuildProgress {
  phase: 'preparing' | 'running' | 'completed' | 'failed';
  command?: string[];
  command_index?: number;
  total_commands?: number;
  completed_commands?: number;
  percent?: number | null;
}

@Component({
  selector: 'app-root',
  standalone: true,
  imports: [CommonModule, FormsModule, MarkdownPipe, WorkspaceHubComponent, FloatingWorkbenchComponent],
  schemas: [CUSTOM_ELEMENTS_SCHEMA],
  templateUrl: './app.component.html',
  styleUrl: './app.component.scss'
})
export class AppComponent implements OnInit, OnDestroy {
  activeModule: WorkspaceModule = 'overview';
  floatingWorkbench = false;
  restoreRunPanel(event: Event): void {
    if (event.defaultPrevented || !(event.currentTarget instanceof HTMLElement)) return;
    const panel = event.currentTarget.querySelector<HTMLElement>('.run-panel-window:popover-open');
    if (!panel) return;
    event.preventDefault();
    panel.hidePopover();
    panel.querySelector<HTMLButtonElement>('.panel-expand')?.focus();
  }

  readonly sideNavigation: {id:WorkspaceModule;label:string;icon:string;group:string}[] = [
    {id:'overview',label:'Overview',icon:'◫',group:'workspace'},
    {id:'architecture',label:'Architecture',icon:'◇',group:'workspace'},
    {id:'developer',label:'Developer',icon:'⌘',group:'workspace'},
    {id:'qa',label:'QA Intelligence',icon:'◎',group:'workspace'},
    {id:'knowledge',label:'Ask Rogers',icon:'✳',group:'workspace'},
    {id:'workflows',label:'Workflow history',icon:'≡',group:'manage'},
    {id:'usage',label:'Copilot usage',icon:'◷',group:'manage'},
    {id:'settings',label:'Settings',icon:'⚙',group:'manage'}
  ];
  navigate(module:WorkspaceModule):void {
    if (this.activeModule === 'developer' && module !== 'developer' && !this.canLeaveRun()) return;
    this.activeModule = module;
    this.floatingWorkbench = false;
  }
  async openDeveloperRun(runId:string):Promise<void> { this.activeModule='developer'; await this.openRun(runId); }
  openDeveloperFix(request:{issueKey:string; summary:string; repository:string}):void {
    if (!this.canLeaveRun()) return;
    // Only opens a prefilled form. It never starts a code change automatically.
    const ticket=this.tickets.find(x=>x.key===request.issueKey) || {
      key:request.issueKey, summary:request.summary, repository_candidates:[request.repository]
    };
    this.selectTicket(ticket);
    this.selectedRepository=request.repository;
    this.branchMode='new';
    this.branchName=`fix/${request.issueKey}`;
    this.activeModule='developer';
    this.floatingWorkbench=false;
    this.loadRepository();
  }

  readonly stages = [
    { id: 'branch', label: 'Prepare local feature branch', group: 'Prepare' },
    { id: 'load_story', label: 'Jira requirements', group: 'Intake' },
    { id: 'architecture', label: 'Plan', group: 'Plan' },
    { id: 'human_approval', label: 'Plan approval', group: 'Plan' },
    { id: 'plan', label: 'Task planning', group: 'Build' },
    { id: 'develop', label: 'Implementation', group: 'Build' },
    { id: 'implementation_review', label: 'Review & edit code', group: 'Review' },
    { id: 'tests', label: 'Build and tests', group: 'Verify' },
    { id: 'code_approval', label: 'Pre-push review', group: 'Review' },
    { id: 'publish', label: 'Approved feature-branch push', group: 'Publish' },
    { id: 'quality', label: 'Existing CI and SonarQube', group: 'Verify' },
    { id: 'summary', label: 'Change summary', group: 'Complete' },
    { id: 'final_decision', label: 'Choose PR or finish', group: 'Complete' },
    { id: 'finish', label: 'Finish without merging', group: 'Complete' }
  ];
  apiUrl = sessionStorage.getItem('ai-dlc-api-url') || window.location.origin;
  apiToken = sessionStorage.getItem('ai-dlc-api-token') || '';
  connected = false;
  mockMode = false;
  connecting = false;
  connectionError = '';
  tickets: any[] = [];
  repositories: any[] = [];
  recentRuns: any[] = [];
  copilotUsage: any = null;
  private usageLoadedAt = 0;
  private usageHandle: number | null = null;
  selectedTicket: any = null;
  selectedRepository = '';
  targets: any[] = [];
  selectedTarget = '';
  selectedStack = '';
  availableStacks: any[] = [];
  availableModels: any[] = [{ id: 'auto', name: 'Auto (organization default)' }];
  selectedModel = 'auto';
  sonarMode: 'auto' | 'required' | 'off' = 'auto';
  repositoryPickerOpen = false;
  activeRepositoryIndex = -1;
  stackDetection: any = null;
  detectedModule = '';
  detectedModules: string[] = [];
  stackLoading = false;
  private stackRequest = 0;
  private repositoryRequest = 0;
  selectedFindings = new Set<string>();
  comparison: any = null;
  monacoDiffReady = false;
  fallbackPatch: string[] = [];
  fallbackChange = -1;
  private diffCache = new Map<string, any>();
  figmaEnabled = false;
  ragEnabled = false;
  fileDiff = "";
  diffOffset = 0;
  diffNext: number | null = null;
  diffLoading = false;
  diffError = "";
  editContent = "";
  editSha = "";
  editPath = "";
  editBusy = false;
  private diffRequest = 0;
  private liveDiffCheckedAt = 0;
  private loadedDigest = "";
  contextRunId = "";
  contextPackage: any = null;
  selectedContextSource = "";
  figmaUrlsText = '';
  figmaSource: 'rest' | 'offline' = 'rest';
  figmaFiles: File[] = [];
  figmaPreview: any = null;
  figmaBusy = false;
  figmaError = '';
  private figmaRevision = 0;
  get figmaUrls(): string[] { return this.figmaUrlsText.split(/\r?\n/).map(x => x.trim()).filter(Boolean); }
  get figmaCandidates(): string[] {
    return Array.from(new Set<string>((String(this.selectedTicket?.description || '').match(/https:\/\/(?:www\.)?figma\.com\/(?:design|file)\/[^\s<>"')\]]+/gi) || []).map(x => x.replace(/[.,;]+$/, ''))));
  }
  invalidateFigma(): void { this.figmaRevision++; this.figmaPreview = null; this.figmaError = ''; this.figmaBusy = false; }
  addFigmaCandidate(url: string): void {
    if (!this.figmaUrls.includes(url)) { this.figmaUrlsText = [...this.figmaUrls, url].join('\n'); this.invalidateFigma(); }
  }
  selectFigmaFiles(event: Event): void {
    this.figmaFiles = Array.from((event.target as HTMLInputElement).files || []);
    this.invalidateFigma();
  }
  private async encodeFigmaFile(file: File): Promise<{name: string, content: string}> {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let binary = '';
    for (let i = 0; i < bytes.length; i += 8192) {
      binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
    }
    return {name: file.name, content: btoa(binary)};
  }
  async previewFigma(): Promise<void> {
    this.invalidateFigma();
    const revision = this.figmaRevision;
    this.figmaBusy = true;
    try {
      let endpoint = '/api/figma/preview';
      let payload: any = {urls: this.figmaUrls};
      if (this.figmaSource === 'offline') {
        if (!this.figmaFiles.length || this.figmaFiles.length > 32 || this.figmaFiles.some(f => !f.size || f.size > 8 * 1024 * 1024) || this.figmaFiles.reduce((sum, f) => sum + f.size, 0) > 24 * 1024 * 1024) {
          this.figmaError = 'Choose nonempty exports: up to 32 files, 8 MiB each and 24 MiB total.';
          return;
        }
        endpoint = '/api/figma/import';
        payload = {files: await Promise.all(this.figmaFiles.map(f => this.encodeFigmaFile(f)))};
      }
      if (revision !== this.figmaRevision) return;
      const result = await firstValueFrom(this.http.post<any>(this.url(endpoint), payload, {headers: this.headers()}));
      if (revision === this.figmaRevision) this.figmaPreview = result;
    } catch (error) { if (revision === this.figmaRevision) this.figmaError = this.errorMessage(error); }
    finally { if (revision === this.figmaRevision) this.figmaBusy = false; }
  }

  steerBusy = false;
  recheckBusy = false;
  targetError = '';
  repositoryNotApproved = false;
  workflowReady = false;
  setupBlockers: string[] = [];
  checkingTarget = false;
  repositoryDefaultBranch = '';
  branches: any[] = [];
  branchName = '';
  branchMode: 'new' | 'existing' = 'new';
  existingBranchInfo: any = null;
  multiRepositoriesText = '';
  multiRunResults: any[] = [];
  multiParentId=''; multiAggregate='';
  multiRunError = '';
  multiRunBusy = false;
  baseBranch = '';
  branchCollisionNotice = '';
  branchesLoading = false;
  branchesError = '';
  repositoriesLoading = false;
  private branchRequest = 0;
  checkedBranch = '';
  get branchSelectionKey(): string {
    return [this.selectedRepository,this.branchMode,this.baseBranch,this.branchName.trim()].join('|');
  }
  get branchReady(): boolean {
    return !!this.checkedBranch && this.checkedBranch === this.branchSelectionKey && !this.checkingBranch && !this.branchError;
  }
  get displayedFiles(): string[] {
    const query = this.fileFilter.trim().toLowerCase();
    return (this.diff.files || []).filter((file: string) => !query || file.toLowerCase().includes(query));
  }
  fileName(path: string): string { return path.split('/').at(-1) || path; }
  fileDirectory(path: string): string { return path.includes('/') ? path.slice(0,path.lastIndexOf('/')) : ''; }
  fileStats = new Map<string, any>();
  checkingBranch = false;
  branchError = '';
  ticketFilter = '';
  repositoryFilter = '';
  repositoryDropdownOpen = false;
  ticketLoading = false;
  startLoading = false;
  requestError = '';
  run: any = null;
  events: any[] = [];
  diff: any = { files: [], diff: '', updated_at: '' };
  selectedDiffFile = '';
  fileFilter = '';
  chatMessages: any[] = [];
  chatText = '';
  chatBusy = false;
  revisionBusy = false;
  approvalComment = '';
  profileName = 'Engineer';
  get profileInitials(): string {
    return this.profileName.trim().split(/\s+/).slice(0,2).map(word => Array.from(word)[0]?.toUpperCase()).join('');
  }

  approver = sessionStorage.getItem('ai-dlc-approver') || '';
  ticketRailCollapsed = sessionStorage.getItem('ai-dlc-rail-collapsed') === '1';
  ticketsCollapsed = sessionStorage.getItem('ai-dlc-tickets-collapsed') === '1';
  runsCollapsed = sessionStorage.getItem('ai-dlc-runs-collapsed') === '1';
  approvalLoading = false;
  private submittedApprovalKey = '';
  finalAction: 'skip_pr' | 'create_pr' = 'skip_pr';
  finalTargetBranch = '';
  finalTargetBranches: any[] = [];
  finalBranchesLoading = false;
  finalBranchesError = '';
  private finalBranchRunId = ''; 
  cancelLoading = false;
  lastUpdated = '';
  private pollHandle: number | null = null;
  private runEpoch = 0;
  private pollRevision = 0;
  private pollInFlight: number | null = null;
  runOpening = '';
  runLoadError: {id:string; message:string} | null = null;
  editOriginal = '';

  private currentRun(epoch: number): boolean { return this.runEpoch === epoch; }

  @HostListener('window:beforeunload', ['$event'])
  protectUnsavedEditor(event: BeforeUnloadEvent): void {
    if (this.editPath && this.editContent !== this.editOriginal) {
      event.preventDefault();
      event.returnValue = '';
    }
  }

  private canLeaveRun(): boolean {
    if (this.editPath && this.editContent !== this.editOriginal) {
      this.requestError = 'Save or discard your current edits before switching workflows.';
      return false;
    }
    if (this.editBusy || this.approvalLoading) {
      this.requestError = 'Wait for the current workflow action to finish.';
      return false;
    }
    return true;
  }

  private resetRun(): void {
    ++this.runEpoch;
    ++this.pollRevision;
    ++this.diffRequest;
    this.pollInFlight = null;
    this.stopPolling();
    this.run = null;
    this.runOpening = '';
    this.runLoadError = null;
    this.events = [];
    this.chatMessages = [];
    this.chatText = '';
    this.chatBusy = this.steerBusy = this.revisionBusy = this.approvalLoading = false;
    this.recheckBusy = this.cancelLoading = false;
    this.approvalComment = this.submittedApprovalKey = '';
    this.selectedFindings.clear();
    this.floatingWorkbench = false;
    this.contextPackage = null;
    this.contextRunId = '';
    this.finalTargetBranch = this.finalBranchRunId = this.finalBranchesError = '';
    this.finalTargetBranches = [];
    this.finalBranchesLoading = false;
    this.finalAction = 'skip_pr';
    this.diff = {files: [], diff: '', reviewable: false};
    this.diffCache.clear();
    this.fileStats.clear();
    this.comparison = null;
    this.diffOffset = 0;
    this.diffNext = null;
    this.fallbackPatch = [];
    this.fallbackChange = -1;
    this.fileDiff = this.fileFilter = this.diffError = this.selectedDiffFile = this.loadedDigest = '';
    this.editPath = this.editContent = this.editSha = this.editOriginal = '';
    this.editBusy = this.diffLoading = this.monacoDiffReady = false;
    this.lastUpdated = '';
    this.liveDiffCheckedAt = 0;
  }

  private async refreshAfterAction(): Promise<void> {
    ++this.pollRevision;
    this.pollInFlight = null;
    this.startPolling();
    await this.refreshRun();
  }


  constructor(private readonly http: HttpClient) {}

  ngOnInit(): void {
    const issue = new URLSearchParams(window.location.search).get('issue');
    document.documentElement.setAttribute('data-ai-dlc-theme',localStorage.getItem('ai-dlc-theme')||'light');
    if (this.apiToken) void this.connect(issue || undefined);
  }

  sidebarOpen = true;
  private sidebarHover = false;
  private sidebarTimer: number | null = null;
  sidebarIntroDone = false;

  private startSidebarTimer(): void {
    if (this.sidebarTimer !== null) return;
    this.sidebarTimer = window.setTimeout(() => { this.sidebarIntroDone = true; if (!this.sidebarHover) this.sidebarOpen = false; }, 5000);
  }
  private resetSidebar(): void {
    if (this.sidebarTimer !== null) window.clearTimeout(this.sidebarTimer);
    this.sidebarTimer = null; this.sidebarHover = false; this.sidebarIntroDone = false; this.sidebarOpen = true;
  }
  onSidebarEnter(): void { this.sidebarHover = true; this.sidebarOpen = true; }
  onSidebarLeave(): void { this.sidebarHover = false; if (this.sidebarIntroDone) this.sidebarOpen = false; }

  ngOnDestroy(): void { this.stopPolling(); this.stopUsagePolling(); this.resetSidebar(); }

  get filteredTickets(): any[] {
    const query = this.ticketFilter.trim().toLowerCase();
    return query ? this.tickets.filter(ticket => `${ticket.key} ${ticket.summary} ${ticket.description}`.toLowerCase().includes(query)) : this.tickets;
  }

  get repositoryOptions(): string[] {
    const query = this.repositoryFilter.trim().toLowerCase();
    const options: string[] = this.repositories.map(repository => repository.full_name);
    const matches = query ? options.filter(name => name.toLowerCase().includes(query)) : options;
    const suggested = new Set<string>((this.selectedTicket?.repository_candidates || []).map((name: string) => name.toLowerCase()));
    const ordered = matches.sort((a, b) => Number(suggested.has(b.toLowerCase())) - Number(suggested.has(a.toLowerCase())) || a.localeCompare(b));
    return ordered.slice(0, 100);
  }

  get repositoryTotalMatches(): number {
    const query = this.repositoryFilter.trim().toLowerCase();
    return this.repositories.filter(repo => repo.full_name.toLowerCase().includes(query)).length;
  }

  repositoryStatus(name: string): string {
    const repository = this.repositories.find(item => item.full_name === name);
    if (!repository) return 'not listed';
    return repository.permissions?.push === false ? 'read only' : 'accessible';
  }

  openRepositoryPicker(): void {
    this.repositoryPickerOpen = true;
    this.repositoryFilter = '';
    this.activeRepositoryIndex = -1;
  }

  chooseRepository(repository: string): void {
    this.repositoryPickerOpen = false;
    this.repositoryFilter = '';
    if (repository === this.selectedRepository) return;
    this.selectedRepository = repository;
    this.loadRepository();
  }

  repositoryKey(event: KeyboardEvent): void {
    if (event.key === 'Escape') {
      this.repositoryPickerOpen = false;
      return;
    }
    if (!['ArrowDown', 'ArrowUp', 'Enter'].includes(event.key)) return;
    if (!this.repositoryPickerOpen) this.openRepositoryPicker();
    const options = this.repositoryOptions;
    if (!options.length) return;
    event.preventDefault();
    if (event.key === 'Enter') {
      if (this.activeRepositoryIndex >= 0) this.chooseRepository(options[this.activeRepositoryIndex]);
      return;
    }
    const delta = event.key === 'ArrowDown' ? 1 : -1;
    this.activeRepositoryIndex = Math.max(0, Math.min(options.length - 1, this.activeRepositoryIndex + delta));
    requestAnimationFrame(() => document.getElementById('repo-option-' + this.activeRepositoryIndex)?.scrollIntoView({block: 'nearest'}));
  }

  get selectedProfile(): string {
    return this.selectedStack || this.targets.find(target => target.name === this.selectedTarget)?.stack || '';
  }

  get stackReady(): boolean {
    return (this.detectedModules.length < 2 || !!this.detectedModule) &&
      !!(this.selectedProfile || this.stackDetection?.stack);
  }

  async detectStack(keepModule = false): Promise<void> {
    if (!keepModule) {
      this.detectedModule = '';
      this.detectedModules = [];
    }
    const request = ++this.stackRequest;
    const ref = this.branchMode === 'existing' ? this.branchName : this.baseBranch;
    this.stackDetection = null;
    this.stackLoading = false;
    if (!this.selectedRepository || !this.selectedTarget || !ref) return;
    const [owner, name] = this.selectedRepository.split('/');
    this.stackLoading = true;
    try {
      const result = await firstValueFrom(this.http.get<any>(
        this.url(`/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/stack-detection`), {
          headers: this.headers(), params: new HttpParams().set('ref', ref).set('target', this.selectedTarget)
            .set('module_path', this.detectedModule)
        }));
      if (request === this.stackRequest) {
        this.stackDetection = result;
        this.detectedModules = result.modules || [];
      }
    } catch (error) {
      if (request === this.stackRequest) this.stackDetection = {status: 'unavailable', message: this.errorMessage(error)};
    } finally {
      if (request === this.stackRequest) this.stackLoading = false;
    }
  }

  stackLabel(name: string): string {
    return this.availableStacks.find(stack => stack.name === name)?.display_name || name;
  }

  get currentApprovalLabel(): string {
    return ({ architecture_approval: 'Approve plan', implementation_review:'Review and edit before validation', code_approval: 'Approve code for push', quality_review: 'Review quality findings', completion_decision: 'Final delivery: optional pull request' } as Record<string, string>)[this.run?.pending_approval?.type || ''] || 'Review workflow';
  }

  get currentFileDiff(): string { return this.fileDiff; }
  async loadFileDiff(file: string, offset = 0): Promise<void> {
    if (!this.run || !file || this.editPath) return;
    const epoch = this.runEpoch;
    const seq = ++this.diffRequest, id = this.run.run_id, digest = this.loadedDigest;
    const key = id + ':' + digest + ':' + file;
    this.selectedDiffFile = file;
    this.diffLoading = true;
    this.diffError = '';
    this.monacoDiffReady = false;
    this.comparison = null;
    const isCurrent = () => this.currentRun(epoch) && seq === this.diffRequest && this.run?.run_id === id && this.loadedDigest === digest;
    try {
      let data: any;
      if (offset) {
        data = await firstValueFrom(this.http.get<any>(this.url(`/api/workflows/${id}/diff/file`), {
          headers: this.headers(), params: new HttpParams().set('path', file).set('offset', String(offset))
        }));
      } else {
        data = this.diffCache.get(key);
        if (!data) {
          const files: string[] = this.diff.files || [];
          const index = files.indexOf(file);
          const neighbors = [files[index + 1], index > 0 ? files[index - 1] : '']
            .filter(path => path && !this.diff.blocked_files?.includes(path) && !this.diffCache.has(id + ':' + digest + ':' + path));
          const batch = await firstValueFrom(this.http.post<any>(this.url(`/api/workflows/${id}/diff/batch`),
            {paths: [file, ...neighbors]}, {headers: this.headers()}));
          if (!isCurrent()) return;
          for (const result of batch.files) {
            if (!result.error) {
              this.diffCache.set(id + ':' + digest + ':' + result.path, result);
              if (this.diffCache.size > 8) this.diffCache.delete(this.diffCache.keys().next().value!);
            }
          }
          data = batch.files.find((result: any) => result.path === file);
        }
      }
      if (!isCurrent()) return;
      if (!data || data.error) {
        this.fileDiff = '';
        this.diffNext = null;
        this.diffError = data?.error || 'Comparison unavailable.';
        return;
      }
      this.comparison = data;
      this.fileDiff = data.diff;
      this.diffOffset = data.offset;
      this.diffNext = data.next_offset;
      this.fallbackPatch = this.fileDiff.split('\n').map((line, idx) => line.startsWith('@@') ? String(idx) : '').filter(Boolean);
      this.fallbackChange = -1;
    } catch (error) {
      if (isCurrent()) {
        this.fileDiff = '';
        this.diffNext = null;
        this.diffError = this.errorMessage(error);
      }
    } finally { if (isCurrent()) this.diffLoading = false; }
  }

  jumpFallback(direction: number): void {
    const length = this.fallbackPatch.length;
    if (!length) return;
    this.fallbackChange = (this.fallbackChange < 0 && direction < 0 ? length - 1 :
      (this.fallbackChange + direction + length) % length);
    document.getElementById('patch-line-' + this.fallbackPatch[this.fallbackChange])?.scrollIntoView({block: 'nearest'});
  }

  onMonacoReady(event: Event): void {
    this.monacoDiffReady = (event as CustomEvent<boolean>).detail;
  }

  onEditorValue(event: Event): void { this.editContent = (event as CustomEvent<string>).detail; }
  async openEditor(): Promise<void> {
    if(!this.run || !this.selectedDiffFile) return;
    const epoch = this.runEpoch, id=this.run.run_id, path=this.selectedDiffFile; this.editBusy=true; this.diffError='';
    try { const result=await firstValueFrom(this.http.get<any>(this.url(`/api/workflows/${id}/edit`),{headers:this.headers(),params:new HttpParams().set('path',path)}));
      if(this.currentRun(epoch) && this.selectedDiffFile===path){
        this.editOriginal=this.editContent=result.content;this.editSha=result.sha256;this.editPath=path;
      }
    } catch(e){if (this.currentRun(epoch)) this.diffError=this.errorMessage(e);}
    finally{if (this.currentRun(epoch)) this.editBusy=false;}
  }
  async saveEditor(): Promise<void> {
    if(!this.run || !this.editPath || this.editBusy) return;
    const epoch = this.runEpoch, id=this.run.run_id,path=this.editPath; this.editBusy=true; this.diffError='';
    try {await firstValueFrom(this.http.put(this.url(`/api/workflows/${id}/edit`),{path,content:this.editContent,sha256:this.editSha},{headers:this.headers()}));
      if(this.currentRun(epoch)){
        this.run.manual_edit_dirty=this.run.pending_approval?.type==='code_approval';
        this.editOriginal=this.editContent; this.editPath=''; this.diffCache.clear(); this.loadedDigest='';
        await this.refreshAfterAction();
      }
    } catch(e){if (this.currentRun(epoch)) this.diffError=this.errorMessage(e);}
    finally{if (this.currentRun(epoch)) this.editBusy=false;}
  }
  async revalidate(): Promise<void> {
    if(!this.run?.pending_approval || this.approvalInFlight || this.editBusy || this.editPath) return;
    this.approvalLoading=true;this.requestError='';
    const epoch = this.runEpoch;
    try {await firstValueFrom(this.http.post(this.url(`/api/workflows/${this.run.run_id}/approval`),{approved:false,approval_type:'code_approval',action:'revalidate'},{headers:this.headers()}));
      if (!this.currentRun(epoch)) return;await this.refreshAfterAction();}
    catch(e){if (!this.currentRun(epoch)) return;this.requestError=this.errorMessage(e);}finally{if (this.currentRun(epoch)) this.approvalLoading=false;}
  }

  get diffLines(): any[] {
    return this.currentFileDiff.split('\n').map((text: string) => ({ text, kind: text.startsWith('+') && !text.startsWith('+++') ? 'added' : text.startsWith('-') && !text.startsWith('---') ? 'removed' : text.startsWith('@@') ? 'hunk' : '' }));
  }

  get latestCiEvent(): any {
    const start = this.events.map(event => event.stage === 'quality' && event.event === 'started').lastIndexOf(true);
    return this.events.slice(Math.max(0, start)).reverse()
      .find((event: any) => event.stage === 'quality' && event.event === 'progress') || null;
  }

  get ciChecks(): any[] {
    return this.stageStatus('quality') === 'running' ? this.latestCiEvent?.checks || [] : this.run?.state?.ci_result?.checks || [];
  }

  private get currentBuildEvents(): any[] {
    const start = this.events.map(event => event.stage === 'tests' && event.event === 'started').lastIndexOf(true);
    return this.events.slice(Math.max(0, start)).filter(event => event.stage === 'tests');
  }

  get buildProgress(): BuildProgress | null {
    return [...this.currentBuildEvents].reverse().find(event => event.event === 'progress') || null;
  }

  get buildOutput(): string {
    return this.currentBuildEvents.filter(event => event.event === 'output')
      .map(event => event.output || '').join('').slice(-20000);
  }

  get ciPercent(): number | null {
    const progress = this.latestCiEvent;
    if (!progress || !Number.isFinite(progress.observed_checks) || progress.observed_checks <= 0 ||
        !Number.isFinite(progress.pending_checks)) return null;
    return Math.min(100, Math.floor(100 * Math.max(0, progress.observed_checks - progress.pending_checks) / progress.observed_checks));
  }

  get completedStageCount(): number { return this.stages.filter(stage => ['complete', 'waiting'].includes(this.stageStatus(stage.id))).length; }

  async connect(issueKey?: string): Promise<void> {
    this.connectionError = '';
    this.connecting = this.repositoriesLoading = true;
    this.apiUrl = this.apiUrl.trim().replace(/\/$/, '');
    try {
      const health = await firstValueFrom(this.http.get<any>(this.url('/health'), { headers: this.headers() }));
      this.mockMode = !!health.mock_mode;
      if (!this.mockMode && !this.apiToken.trim()) {
        this.connectionError = 'Enter the local API bearer token to connect.';
        return;
      }
      const [, repositories, stackResult] = await Promise.all([
        this.loadTickets(),
        firstValueFrom(this.http.get<any>(this.url('/api/repositories'), { headers: this.headers() })),
        firstValueFrom(this.http.get<any>(this.url('/api/stacks'), { headers: this.headers() }))
      ]);
      this.availableStacks = stackResult.stacks || [];
      try {
        const modelResult = await firstValueFrom(this.http.get<any>(this.url('/api/copilot/models'), { headers: this.headers() }));
        this.availableModels = modelResult.models || this.availableModels;
      } catch { /* Auto model still works if SDK model listing is blocked */ }
      this.repositories = repositories.repositories || [];
      this.connected = true;
      void firstValueFrom(this.http.get<any>(this.url('/api/profile'), {headers:this.headers()}))
        .then(profile => { if (this.connected) this.profileName = profile.display_name; })
        .catch(() => {});
      this.startSidebarTimer();
      sessionStorage.setItem('ai-dlc-api-url', this.apiUrl);
      sessionStorage.setItem('ai-dlc-api-token', this.apiToken);
      await this.loadRuns();
      void this.loadCopilotUsage();
      if (this.usageHandle === null) this.usageHandle = window.setInterval(() => void this.loadCopilotUsage(), 60000);
      if (issueKey) this.selectTicket(this.tickets.find(ticket => ticket.key.toLowerCase() === issueKey.toLowerCase()) || null);
    } catch (error) { this.connected = false; this.connectionError = this.errorMessage(error); }
    finally { this.connecting = this.repositoriesLoading = false; }
  }

  async loadRuns(): Promise<void> {
    try {
      const data = await firstValueFrom(this.http.get<any>(this.url('/api/workflows'), { headers: this.headers() }));
      this.recentRuns = data.runs || [];
    } catch (error) { this.requestError = this.errorMessage(error); }
  }

  async loadCopilotUsage(): Promise<void> {
    this.usageLoadedAt = Date.now();
    try {
      this.copilotUsage = await firstValueFrom(this.http.get<any>(this.url('/api/copilot/usage'), { headers: this.headers() }));
    } catch { /* usage is informational; the console works without it */ }
  }

  get premiumQuota(): any { return this.copilotUsage?.quota?.premium_interactions || null; }

  get premiumUsedPercent(): number | null {
    const q = this.premiumQuota;
    if (!q || q.is_unlimited_entitlement) return null;
    if (q.remaining_percentage != null) return Math.max(0, 100 - Number(q.remaining_percentage));
    return q.entitlement_requests ? (Number(q.used_requests) / Number(q.entitlement_requests)) * 100 : null;
  }

  usageAgents(usage: any): any[] {
    return Object.entries(usage?.by_agent || {}).map(([name, value]: [string, any]) => ({ name, ...value }));
  }

  usageModels(usage: any): any[] {
    return Object.entries(usage?.by_model || {}).map(([name, value]: [string, any]) => ({ name, ...value }));
  }

  async openRun(runId: string): Promise<void> {
    if (!this.canLeaveRun() || this.run?.run_id === runId) return;
    this.resetRun();
    const epoch = this.runEpoch;
    this.runOpening = runId;
    this.requestError = '';
    try {
      const run = await firstValueFrom(this.http.get<any>(this.url(`/api/workflows/${runId}`), { headers: this.headers() }));
      if (!this.currentRun(epoch)) return;
      this.run = run;
      this.runOpening = '';
      this.startPolling();
      await this.refreshRun();
    } catch (error) { if (this.currentRun(epoch)) this.runLoadError = {id:runId, message:this.errorMessage(error)}; }
    finally { if (this.currentRun(epoch)) this.runOpening = ''; }
  }

  async loadTickets(): Promise<void> {
    this.ticketLoading = true;
    try {
      const collected: any[] = [];
      let cursor: string | null = null;
      let startAt = 0;
      const seenPages = new Set<string>();
      do {
        let params = new HttpParams().set('page_size', '100').set('start_at', String(startAt));
        if (cursor) params = params.set('cursor', cursor);
        const page = await firstValueFrom(this.http.get<any>(this.url('/api/jira/my-issues'), { headers: this.headers(), params }));
        collected.push(...(page.issues || []));
        const next = page.next_page;
        if (next == null) break;
        const key = String(next);
        if (seenPages.has(key)) throw new Error('Jira returned a repeated pagination cursor');
        seenPages.add(key);
        cursor = typeof next === 'string' ? next : null;
        startAt = typeof next === 'number' ? next : 0;
      } while (true);
      this.tickets = collected;
    } catch (error) { this.requestError = this.errorMessage(error); }
    finally { this.ticketLoading = false; }
  }

  selectTicket(ticket: any): void {
    if (!this.canLeaveRun()) return;
    this.resetRun();
    this.selectedTicket = ticket;
    this.repositoryPickerOpen = false;
    ++this.repositoryRequest;
    ++this.branchRequest;
    this.checkedBranch = '';
    this.checkingBranch = this.branchesLoading = this.checkingTarget = false;
    this.branchesError = '';
    ++this.stackRequest;
    this.stackLoading = false;
    this.stackDetection = null;
    this.detectedModule = '';
    this.detectedModules = [];
    this.ragEnabled = false; this.figmaEnabled = false; this.figmaUrlsText = ''; this.figmaSource = 'rest'; this.figmaFiles = []; this.invalidateFigma();
    const suggested = ticket?.repository_candidates?.length === 1 ? ticket.repository_candidates[0] : '';
    this.selectedRepository = this.repositories.some(repo => repo.full_name.toLowerCase() === suggested.toLowerCase()) ? suggested : '';
    this.repositoryFilter = '';
    this.targets = [];
    this.selectedTarget = '';
    this.selectedStack = '';
    this.targetError = '';
    this.repositoryNotApproved = false;
    this.workflowReady = false;
    this.setupBlockers = [];
    this.repositoryDefaultBranch = '';
    this.branches = [];
    this.baseBranch = '';
    this.branchCollisionNotice = '';
    this.branchError = '';
    this.branchMode = 'new'; this.existingBranchInfo = null;
    this.branchName = ticket ? `feature/${ticket.key}` : '';
    this.requestError = '';
    if (this.selectedRepository) this.loadRepository();
  }

  loadRepository(): void {
    this.selectedStack = '';
    this.branchCollisionNotice = '';
    this.branchError = '';
    this.baseBranch = '';
    this.branches = [];
    this.checkedBranch = '';
    this.checkingBranch = false;
    ++this.branchRequest;
    ++this.stackRequest;
    this.stackDetection = null;
    const request = ++this.repositoryRequest;
    void Promise.all([this.loadTargets(), this.loadBranches()]).then(() => {
      if (request === this.repositoryRequest && !this.branchesError) void this.detectStack();
    });
  }

  async loadTargets(): Promise<void> {
    if (!this.selectedRepository) return;
    this.targetError = '';
    this.repositoryNotApproved = false;
    this.workflowReady = false;
    this.setupBlockers = [];
    this.targets = [];
    this.selectedTarget = '';
    const [owner, name] = this.selectedRepository.split('/');
    if (!owner || !name) return;
    const request = this.repositoryRequest;
    this.checkingTarget = true;
    try {
      const result = await firstValueFrom(this.http.get<any>(this.url(`/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/targets`), { headers: this.headers() }));
      if (request !== this.repositoryRequest) return;
      this.repositoryDefaultBranch = result.default_branch || '';
      if (!result.approved) { this.repositoryNotApproved = true; this.setupBlockers = result.setup_blockers || []; return; }
      this.targets = result.targets || [];
      this.workflowReady = result.workflow_ready === true;
      this.setupBlockers = result.setup_blockers || [];
      if (this.targets.length === 1) this.selectedTarget = this.targets[0].name;
    } catch (error) { if (request === this.repositoryRequest) this.targetError = this.errorMessage(error); }
    finally { if (request === this.repositoryRequest) this.checkingTarget = false; }
  }

  async loadBranches(): Promise<void> {
    if (!this.selectedRepository) return;
    const request = this.repositoryRequest;
    const [owner, name] = this.selectedRepository.split('/');
    if (!owner || !name) return;
    this.branchesLoading = true;
    this.branchesError = '';
    try {
      const result = await firstValueFrom(this.http.get<any>(this.url(`/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/branches`), { headers: this.headers() }));
      if (request !== this.repositoryRequest) return;
      this.branches = result.branches || [];
      this.baseBranch = result.default_branch || this.branches[0]?.name || '';
      if (!this.baseBranch) this.branchesError = 'No accessible branches were returned for this repository.';
      else void this.checkBranch();
    } catch (error) { if (request === this.repositoryRequest) this.branchesError = this.errorMessage(error); }
    finally { if (request === this.repositoryRequest) this.branchesLoading = false; }
  }

  async checkBranch(): Promise<void> {
    const request = ++this.branchRequest;
    const key = this.branchSelectionKey;
    const active = () => request === this.branchRequest && key === this.branchSelectionKey;
    this.checkedBranch = this.branchError = '';
    this.checkingBranch = false;
    if (!this.selectedRepository || !this.branchName.trim() || !this.baseBranch) return;
    this.existingBranchInfo = null;
    const [owner, name] = this.selectedRepository.split('/');
    if (!owner || !name) return;
    const requested = this.branchName.trim();
    const existing = this.branchMode === 'existing';
    const endpoint = existing ? 'branch-summary' : 'branch-check';
    this.checkingBranch = true;
    try {
      const result = await firstValueFrom(this.http.get<any>(
        this.url(`/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/${endpoint}`), {
          headers: this.headers(), params: new HttpParams().set('branch', requested).set('base_branch', this.baseBranch)
        }));
      if (!active()) return;
      if (existing) {
        this.existingBranchInfo = result;
        if (!result.exists) this.branchError = 'The working branch does not exist or is unavailable.';
        else if (result.protected) this.branchError = 'This branch is protected and cannot be modified by AI DLC.';
      } else if (result.branch_name) {
        this.branchName = result.branch_name;
        this.branchCollisionNotice = requested === result.branch_name ? '' : `${requested} already exists. Using ${result.branch_name}.`;
      } else {
        this.branchError = 'No available working branch name was returned.';
      }
      if (!this.branchError) this.checkedBranch = this.branchSelectionKey;
    } catch (error) { if (active()) this.branchError = this.errorMessage(error); }
    finally { if (request === this.branchRequest) this.checkingBranch = false; }
  }

  changeBranchMode(value: 'new' | 'existing'):void {
    this.branchMode=value;
    this.existingBranchInfo=null;
    this.changeBranchName(value==='new' && this.selectedTicket ? `feature/${this.selectedTicket.key}` : '');
    void this.checkBranch();
    if (value === 'new') void this.detectStack();
  }

  changeBranchName(value: string): void {
    this.branchName = value;
    ++this.branchRequest;
    this.checkingBranch = false;
    this.checkedBranch = this.branchCollisionNotice = this.branchError = '';
    if (this.branchMode === 'existing') void this.detectStack();
  }

  chooseDifferentBranch(): void { this.changeBranchName(''); }

  changeBaseBranch(value: string): void {
    this.baseBranch = value;
    this.branchCollisionNotice = '';
    void this.checkBranch();
    void this.detectStack();
  }

  async startMultiWorkflow():Promise<void> {
    if (!this.selectedTicket || this.multiRunBusy) return;
    this.multiRunError=''; this.multiRunResults=[];
    const lines=this.multiRepositoriesText.split('\n').map(line=>line.trim()).filter(Boolean);
    if(!lines.length || lines.length>8){this.multiRunError='Enter 1–8 repositories, one per line.';return;}
    const repositories=lines.map(line=>{
      const [repository,target,branch_name,base_branch,mode]=line.split('|').map(x=>x.trim());
      return {repository, ...(target?{target}:{}), branch_name:branch_name||`feature/${this.selectedTicket.key}`,
        base_branch:base_branch||'main', branch_mode:mode==='existing'?'existing':'new'};
    });
    if(repositories.some(row=>!row.repository || !/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(row.repository))){
      this.multiRunError='Each line must start with owner/repository.';return;
    }
    if(!window.confirm(`Start ${repositories.length} independent repository workflows? Each requires individual plan and code approval.`))return;
    this.multiRunBusy=true;
    try{
      const result=await firstValueFrom(this.http.post<any>(this.url('/api/v1/developer/multi-run'),{
        confirm:true,common:{jira_key:this.selectedTicket.key,model:this.selectedModel,sonar_mode:this.sonarMode},
        repositories}, {headers:this.headers()}));
      this.multiParentId=result.id;this.multiRunResults=result.children||[];
      await this.refreshMultiStatus();
      await this.loadRuns();
    }catch(error){this.multiRunError=this.errorMessage(error);}finally{this.multiRunBusy=false;}
  }

  async refreshMultiStatus():Promise<void>{
    if(!this.multiParentId)return;
    try{
      const result=await firstValueFrom(this.http.get<any>(this.url(`/api/v1/workflows/multi/${this.multiParentId}`),{headers:this.headers()}));
      this.multiRunResults=result.children||[];
      this.multiAggregate=result.aggregate || 'unknown';
    }catch(err){this.multiRunError=this.errorMessage(err);}
  }

  async startWorkflow(): Promise<void> {
    if (!this.selectedTicket || !this.selectedRepository || !this.selectedTarget || !this.workflowReady || !this.stackReady || !this.branchReady || this.checkingTarget || this.branchesLoading || this.stackLoading || !this.branchName.trim() || !this.baseBranch || this.startLoading) return;
    if (this.figmaEnabled && (!this.figmaPreview || this.figmaBusy)) return;
    if (!this.canLeaveRun()) return;
    const epoch = this.runEpoch;
    this.startLoading = true;
    this.requestError = '';
    try {
      const body = { jira_key: this.selectedTicket.key, repository: this.selectedRepository, target: this.selectedTarget,
        branch_mode: this.branchMode, branch_name: this.branchName.trim(), base_branch: this.baseBranch,
        model: this.selectedModel, sonar_mode: this.sonarMode, rag_enabled: this.ragEnabled, review_before_validation:true,
        ...(this.detectedModule ? {module_path: this.detectedModule} : {}),
        ...(this.selectedProfile ? { stack: this.selectedProfile } : {}),
        ...(this.figmaEnabled ? {figma_source: this.figmaSource, figma_urls: this.figmaSource === 'rest' ? this.figmaUrls : [], figma_snapshot_id: this.figmaPreview.snapshot_id} : {}) };
      const started = await firstValueFrom(this.http.post<any>(this.url('/api/workflows'), body, { headers: this.headers() }));
      if (!this.currentRun(epoch)) { void this.loadRuns(); return; }
      this.resetRun();
      this.run = started;
      this.branchName = started.state.branch;
      this.startPolling();
      await this.refreshRun();
      await this.loadRuns();
    } catch (error: any) {
      if (!this.currentRun(epoch)) return;
      if (error?.status === 409 && this.selectedRepository) {
        await this.checkBranch();
        if (this.branchCollisionNotice) { this.requestError = ''; return; }
      }
      this.requestError = this.errorMessage(error);
    }
    finally { this.startLoading = false; }
  }

  async cancelRun(): Promise<void> {
    if (!this.run || this.cancelLoading || !['running', 'awaiting_approval'].includes(this.run.phase)) return;
    if (!window.confirm('Cancel this workflow? Already published commits or PRs will remain on GitHub.')) return;
    this.cancelLoading = true;
    const epoch = this.runEpoch;
    try {
      const updatedRun = await firstValueFrom(this.http.post<any>(this.url(`/api/workflows/${this.run.run_id}/cancel`), {}, { headers: this.headers() }));
      if (!this.currentRun(epoch)) return;
      this.run = updatedRun;
      this.stopPolling();
      await this.refreshAfterAction();
      await this.loadRuns();
    } catch (error) { if (!this.currentRun(epoch)) return; this.requestError = this.errorMessage(error); }
    finally { if (this.currentRun(epoch)) this.cancelLoading = false; }
  }

  async loadFinalBranches(): Promise<void> {
    if (!this.run || this.finalBranchesLoading || this.finalBranchRunId === this.run.run_id) return;
    const epoch = this.runEpoch;
    const runId = this.run.run_id;
    const [owner, name] = (this.run.state.repository || '').split('/');
    if (!owner || !name) return;
    this.finalBranchesLoading = true;
    this.finalBranchesError = '';
    try {
      const response = await firstValueFrom(this.http.get<any>(
        this.url(`/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/branches`),
        { headers: this.headers() }));
      if (!this.currentRun(epoch) || this.run?.run_id !== runId) return;
      this.finalTargetBranches = (response.branches || [])
        .filter((branch: any) => branch.name && branch.name !== this.run.state.branch)
        .sort((a: any, b: any) => Number(b.name.startsWith('release/')) - Number(a.name.startsWith('release/')) || a.name.localeCompare(b.name));
      this.finalTargetBranch = '';
      this.finalBranchRunId = runId;
    } catch (error) {
      if (this.currentRun(epoch)) this.finalBranchesError = this.errorMessage(error);
    } finally { if (this.currentRun(epoch)) this.finalBranchesLoading = false; }
  }

  get copilotActivity(): any[] {
    return this.events.filter(e => e.stage === 'copilot' &&
      (e.event === 'agent_reply' || e.event === 'agent_activity' || e.event === 'steered')).slice(-18);
  }

  get approvalInFlight(): boolean {
    return this.approvalLoading || this.revisionBusy || (!!this.submittedApprovalKey && this.submittedApprovalKey === this.approvalKey(this.run));
  }

  private approvalKey(run: any): string {
    const pending = run?.pending_approval;
    return pending && run.phase === 'awaiting_approval' ? `${run.run_id}:${pending.type}:${pending.change_digest || this.events.filter(event => event.event === 'awaiting_approval').at(-1)?.id || ''}` : '';
  }

  get canSteer(): boolean { return this.run?.phase === 'running' && !!this.run?.agent_busy; }

  async steerAgent(): Promise<void> {
    const message = this.chatText.trim();
    if (!message || !this.canSteer || this.steerBusy) return;
    this.steerBusy = true;
    this.requestError = '';
    const epoch = this.runEpoch;
    try {
      await firstValueFrom(this.http.post(this.url(`/api/workflows/${this.run.run_id}/steer`), { message }, { headers: this.headers() }));
      if (!this.currentRun(epoch)) return;
      this.chatText = '';
      await this.refreshChat();
    } catch (error) { if (!this.currentRun(epoch)) return; this.requestError = this.errorMessage(error); }
    finally { if (this.currentRun(epoch)) this.steerBusy = false; }
  }

  toggleFinding(id: string, selected: boolean): void {
    if (selected) this.selectedFindings.add(id);
    else this.selectedFindings.delete(id);
  }

  get selectedFixable(): boolean {
    return this.selectedFindings.size > 0 && [...this.selectedFindings].every(id =>
      this.run?.pending_approval?.findings?.some((finding: any) => finding.id === id && finding.fixable));
  }

  async reviewAction(action: string): Promise<void> {
    if (!this.run?.pending_approval || this.approvalInFlight) return;
    this.approvalLoading = true;
    this.requestError = '';
    const epoch = this.runEpoch;
    try {
      const updatedRun = await firstValueFrom(this.http.post<any>(this.url(`/api/workflows/${this.run.run_id}/approval`), {
        approved: false, approval_type: this.run.pending_approval.type, action,
        finding_ids: [...this.selectedFindings], comment: this.approvalComment.trim(), approver: this.approver.trim() || 'Reviewer'
      }, {headers: this.headers()}));
      if (!this.currentRun(epoch)) return;
      this.run = updatedRun;
      this.selectedFindings.clear();
      this.approvalComment = '';
      await this.refreshAfterAction();
    } catch (error) { if (!this.currentRun(epoch)) return; this.requestError = this.errorMessage(error); }
    finally { if (this.currentRun(epoch)) this.approvalLoading = false; }
  }

  async recheckQuality(): Promise<void> {
    if (!this.run || this.recheckBusy || this.run.phase !== 'failed') return;
    this.recheckBusy = true;
    this.requestError = '';
    const epoch = this.runEpoch;
    try {
      await firstValueFrom(this.http.post(this.url(`/api/workflows/${this.run.run_id}/recheck-quality`), {}, { headers: this.headers() }));
      if (!this.currentRun(epoch)) return;
      await this.refreshAfterAction();
    } catch (error) { if (!this.currentRun(epoch)) return; this.requestError = this.errorMessage(error); }
    finally { if (this.currentRun(epoch)) this.recheckBusy = false; }
  }

  get canChat(): boolean {
    return !!this.run && ['awaiting_approval', 'completed', 'failed', 'rejected'].includes(this.run.phase);
  }

  async refreshChat(poll?: number): Promise<void> {
    if (!this.run) return;
    const epoch = this.runEpoch;
    try {
      const response = await firstValueFrom(this.http.get<any>(this.url(`/api/workflows/${this.run.run_id}/chat`), { headers: this.headers() }));
      if (!this.currentRun(epoch) || (poll != null && poll !== this.pollRevision)) return;
      this.chatMessages = response.messages || [];
    } catch { /* main workflow polling remains active if chat history cannot load */ }
  }

  async sendChat(): Promise<void> {
    const message = this.chatText.trim();
    if (!message || !this.canChat || this.chatBusy) return;
    this.chatBusy = true;
    this.requestError = '';
    const epoch = this.runEpoch;
    try {
      await firstValueFrom(this.http.post(this.url(`/api/workflows/${this.run.run_id}/chat`), { message }, { headers: this.headers() }));
      if (!this.currentRun(epoch)) return;
      this.chatText = '';
      await this.refreshChat();
    } catch (error) { if (!this.currentRun(epoch)) return; this.requestError = this.errorMessage(error); }
    finally { if (this.currentRun(epoch)) this.chatBusy = false; }
  }

  async requestRevision(): Promise<void> {
    if (!this.run?.pending_approval || this.revisionBusy || !this.approvalComment.trim()) return;
    if (!['architecture_approval', 'implementation_review', 'code_approval'].includes(this.run.pending_approval.type)) return;
    this.revisionBusy = true;
    this.requestError = '';
    const key = this.approvalKey(this.run);
    const epoch = this.runEpoch;
    try {
      await firstValueFrom(this.http.post(this.url(`/api/workflows/${this.run.run_id}/approval`), {
        approved: false, approval_type: this.run.pending_approval.type,
        action: 'revise', comment: this.approvalComment.trim(),
        approver: this.approver.trim() || 'Reviewer'
      }, { headers: this.headers() }));
      if (!this.currentRun(epoch)) return;
      this.submittedApprovalKey = key;
      this.approvalComment = '';
      await this.refreshAfterAction();
    } catch (error) { if (!this.currentRun(epoch)) return; this.submittedApprovalKey = ''; this.requestError = this.errorMessage(error); }
    finally { if (this.currentRun(epoch)) this.revisionBusy = false; }
  }

  async decide(approved: boolean): Promise<void> {
    if (!this.run?.pending_approval || this.approvalLoading || (approved && (this.run.manual_edit_dirty || this.editBusy || this.editPath))) return;
    if (approved && this.run.pending_approval.type === 'completion_decision' &&
        this.finalAction === 'create_pr' && !this.finalTargetBranch) {
      this.requestError = 'Select a PR destination branch, or choose Finish without PR.';
      return;
    }
    this.approvalLoading = true;
    this.requestError = '';
    const key = this.approvalKey(this.run);
    const epoch = this.runEpoch;
    try {
      await firstValueFrom(this.http.post(this.url(`/api/workflows/${this.run.run_id}/approval`), {
        approved, approval_type: this.run.pending_approval.type, comment: this.approvalComment, approver: this.approver.trim() || 'Reviewer',
        change_digest: this.run.pending_approval.change_digest || null,
        context_version: this.run.state.context_version || null,
        ...(approved && this.run.pending_approval.type === 'completion_decision' ?
          { action: this.finalAction, target_branch: this.finalAction === 'create_pr' ? this.finalTargetBranch : null } : {})
      }, { headers: this.headers() }));
      if (!this.currentRun(epoch)) return;
      sessionStorage.setItem('ai-dlc-approver', this.approver.trim() || 'Reviewer');
      this.submittedApprovalKey = key;
      this.approvalComment = '';
      await this.refreshAfterAction();
    } catch (error) { if (!this.currentRun(epoch)) return; this.submittedApprovalKey = ''; this.requestError = this.errorMessage(error); }
    finally { if (this.currentRun(epoch)) this.approvalLoading = false; }
  }

  async refreshRun(): Promise<void> {
    if (!this.run || this.pollInFlight !== null) return;
    const epoch = this.runEpoch, poll = ++this.pollRevision;
    this.pollInFlight = poll;
    const active = () => this.currentRun(epoch) && this.pollRevision === poll;
    try {
      const requestedRun = this.run.run_id;
      const [run, eventResponse] = await Promise.all([
        firstValueFrom(this.http.get<any>(this.url(`/api/workflows/${this.run.run_id}`), { headers: this.headers() })),
        firstValueFrom(this.http.get<any>(this.url(`/api/workflows/${this.run.run_id}/events`), { headers: this.headers(), params: new HttpParams().set('after', String(this.events.at(-1)?.id || 0)) }))
      ]);
      if (!active() || this.run?.run_id !== requestedRun) return;
      if (this.run.pending_approval?.type !== run.pending_approval?.type) this.selectedFindings.clear();
      this.run = run;
      const contextKey = run.run_id + ':' + (run.state.context_version || '');
      if (run.state.context_ready && this.contextRunId !== contextKey) {
        try { const context = await firstValueFrom(this.http.get<any>(this.url(`/api/workflows/${run.run_id}/context`), {headers:this.headers()})); if (!active()) return;
          this.contextPackage = context; this.contextRunId = contextKey; } catch { /* retry on next poll */ }
      }
      if (!active()) return;
      // A stale poll can still show the checkpoint just submitted; keep loading until the backend moves on.
      if (this.submittedApprovalKey && this.submittedApprovalKey !== this.approvalKey(run)) this.submittedApprovalKey = '';
      // Chat is checkpoint-gated; do not send messages while the editing agent works.
      if (['awaiting_approval', 'completed', 'failed', 'rejected'].includes(run.phase)) {
        await this.refreshChat(poll);
        if (!active()) return;
      }
      if (run.pending_approval?.type === 'completion_decision' && this.finalBranchRunId !== run.run_id) {
        void this.loadFinalBranches();
      }
      this.events = [...this.events, ...(eventResponse.events || [])];
      this.events = this.events.slice(-3000);
      let remainingOutput = 20000;
      for (let index = this.events.length - 1; index >= 0; index--) {
        const event = this.events[index];
        if (event.stage !== 'tests' || event.event !== 'output') continue;
        const output: string = event.output || '';
        event.output = remainingOutput > 0 ? output.slice(-remainingOutput) : '';
        remainingOutput = Math.max(0, remainingOutput - output.length);
      }
      if (this.contextRunId !== contextKey) this.contextPackage = null;
      const revision = [run.run_id, run.state.repository, run.state.branch, run.state.base_sha, run.state.commit_sha].join(':');
      const reviewKey = revision + ':' + (run.pending_approval?.change_digest || run.pending_approval?.type || run.phase) + ':' + !!run.manual_edit_dirty + ':' + (this.events.filter(e=>e.event==='awaiting_approval').at(-1)?.id || 0);
      const live = run.phase === 'running' && ['develop','remediate'].some(stage => this.stageStatus(stage) === 'running');
      const liveRefresh = live && Date.now() - this.liveDiffCheckedAt >= 7500;
      const snapshotReady = ['code_approval','implementation_review','quality_review','completion_decision'].includes(run.pending_approval?.type)
        || ['completed','failed','rejected','cancelled'].includes(run.phase);
      if (liveRefresh || (snapshotReady && reviewKey !== this.loadedDigest)) {
        if (liveRefresh) this.liveDiffCheckedAt = Date.now();
        try {
          const diff = await firstValueFrom(this.http.get<any>(this.url(`/api/workflows/${run.run_id}/diff`), {headers:this.headers()}));
          if (!active()) return;
          const stamp = snapshotReady ? reviewKey : revision + ':' + diff.snapshot;
          if (stamp !== this.loadedDigest) {
            this.diff = diff;
            this.fileStats = new Map((diff.manifest || []).map((row: any) => [row.path,row]));
            this.loadedDigest = stamp;
            this.diffCache.clear();
            if (!this.selectedDiffFile || !this.diff.files.includes(this.selectedDiffFile) || this.diff.blocked_files?.includes(this.selectedDiffFile)) {
              this.selectedDiffFile = this.diff.files.find((file: string) => !this.diff.blocked_files?.includes(file)) || '';
            }
            if (this.selectedDiffFile && !this.editPath && !this.mockMode) void this.loadFileDiff(this.selectedDiffFile);
            else if (!this.selectedDiffFile) { this.comparison = null; this.fileDiff = ''; }
          }
        } catch(error) { if (active()) this.diffError = this.errorMessage(error); }
      }
      if (!active()) return;
      this.lastUpdated = new Date().toLocaleTimeString();
      // Account quota needs a Copilot CLI round-trip, so refresh it less often than the run.
      if (Date.now() - this.usageLoadedAt > 30000) void this.loadCopilotUsage();
      if (['completed', 'failed', 'rejected', 'cancelled'].includes(run.phase)) {
        this.stopPolling();
        // The events request may have been served before the final stage events were stored.
        const tail = await firstValueFrom(this.http.get<any>(this.url(`/api/workflows/${run.run_id}/events`), {
          headers: this.headers(), params: new HttpParams().set('after', String(this.events.at(-1)?.id || 0)) }));
        if (!active()) return;
        this.events = [...this.events, ...(tail.events || [])];
        void this.loadCopilotUsage();
        void this.loadRuns();
      }
    } catch (error) { if (active()) this.requestError = this.errorMessage(error); }
    finally { if (this.pollInFlight === poll) this.pollInFlight = null; }
  }

  stageStatus(stageId: string): string {
    const approvalStage: Record<string, string> = { architecture_approval: 'human_approval', implementation_review:'implementation_review', code_approval: 'code_approval', completion_decision: 'final_decision' };
    if (approvalStage[this.run?.pending_approval?.type || ''] === stageId) return 'waiting';
    if (!this.run) return 'queued';
    const records = this.events.filter((event: any) => event.stage === stageId);
    const started = [...records].reverse().find((event: any) => event.event === 'started');
    const completed = [...records].reverse().find((event: any) => event.event === 'completed');
    if (started && (!completed || started.id > completed.id)) {
      return this.run.phase === 'failed' ? 'failed' : this.run.phase === 'cancelled' ? 'cancelled' :
        this.run.phase === 'completed' ? 'complete' : 'running';
    }
    if (completed) return ['failed', 'tests_failed', 'quality_failed'].includes(completed.status) ? 'failed' : 'complete';
    if (this.run.phase === 'failed' && stageId === 'quality' && this.run.state.quality_result?.passed === false) return 'failed';
    // Recovered runs finish outside the graph and emit no stage events for the final steps.
    if (this.run.phase === 'completed' && ['summary', 'final_decision', 'finish'].includes(stageId) &&
        (this.run.state?.completion_summary || ['completed_with_pr', 'completed_without_pr'].includes(this.run.state?.status))) return 'complete';
    return 'queued';
  }

  stageTime(stageId: string): string {
    const event = [...this.events].reverse().find((item: any) => item.stage === stageId);
    return event ? new Date(event.time).toLocaleTimeString() : '';
  }

  statusLabel(status: string): string {
    return ({ running: 'In progress', waiting: 'Review needed', complete: 'Complete', failed: 'Failed', cancelled: 'Cancelled', queued: 'Queued' } as Record<string, string>)[status] || status;
  }

  showWorkflow(): void { if (this.canLeaveRun()) { this.resetRun(); this.requestError = ''; } }
  toggleTicketRail(): void { this.ticketRailCollapsed = !this.ticketRailCollapsed; sessionStorage.setItem('ai-dlc-rail-collapsed', this.ticketRailCollapsed ? '1' : '0'); }
  toggleTickets(): void { this.ticketsCollapsed = !this.ticketsCollapsed; sessionStorage.setItem('ai-dlc-tickets-collapsed', this.ticketsCollapsed ? '1' : '0'); }
  toggleRuns(): void { this.runsCollapsed = !this.runsCollapsed; sessionStorage.setItem('ai-dlc-runs-collapsed', this.runsCollapsed ? '1' : '0'); }
  clearSession(): void { if (!this.canLeaveRun()) return; this.resetRun(); this.profileName = 'Engineer'; this.resetSidebar(); this.activeModule = 'overview'; this.floatingWorkbench=false; this.stopPolling(); this.stopUsagePolling(); this.copilotUsage = null; sessionStorage.removeItem('ai-dlc-api-token'); this.apiToken = ''; this.connected = false; this.tickets = []; this.repositories = []; this.run = null; this.chatMessages = []; }
  openPullRequest(): void { if (this.run?.state.pr_url) window.open(this.run.state.pr_url, '_blank', 'noopener,noreferrer'); }
  isApproval(type: string): boolean { return this.run?.pending_approval?.type === type; }
  private startPolling(): void { this.stopPolling(); this.pollHandle = window.setInterval(() => void this.refreshRun(), 2500); }
  private stopPolling(): void { if (this.pollHandle !== null) window.clearInterval(this.pollHandle); this.pollHandle = null; }
  private stopUsagePolling(): void { if (this.usageHandle !== null) window.clearInterval(this.usageHandle); this.usageHandle = null; }
  private url(path: string): string { return `${this.apiUrl.replace(/\/$/, '')}${path}`; }
  private headers(): HttpHeaders { return new HttpHeaders({ Authorization: `Bearer ${this.apiToken}` }); }
  private errorMessage(error: any): string {
    const detail = error?.error?.detail;
    if (detail?.repository_candidates) return `The ticket mentions multiple repositories: ${detail.repository_candidates.join(', ')}. Select the intended repository before starting.`;
    return typeof detail === 'string' ? detail : detail?.message || error?.message || `Request failed (${error?.status || 'network'}).`;
  }
}
