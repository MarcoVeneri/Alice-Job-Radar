(() => {
  let cached;
  let expires = 0;
  let cachedDay;
  async function read(table, query) {
    const cfg = window.ALICE_RADAR_CONFIG.sync;
    const response = await fetch(cfg.url + "/rest/v1/" + table + "?" + query, {
      headers: {apikey: cfg.publishableKey}, cache: "no-store", signal: AbortSignal.timeout(6000)
    });
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json();
  }
  const dayInRome = () => new Intl.DateTimeFormat("sv-SE", {timeZone:"Europe/Rome"}).format(new Date());
  const rank = run => ({complete:4, partial:3, running:2, in_progress:2, failed:1, queued:0})[run?.status] ?? -1;
  window.mergeAliceClock = async function(payload) {
    const day = dayInRome();
    if (day !== cachedDay || Date.now() >= expires) {
      cachedDay = day;
      expires = Date.now() + 20000;
      cached = Promise.allSettled([
        read("alice_scan_slots", "select=slot,run&day=eq." + day),
        read("alice_direct_jobs", "select=job&order=job_id"),
        read("rpc/alice_catalog_timing", "")
      ]);
    }
    const [slots, listings, timing] = await cached;
    // Runtime evidence from both successful database reads; never infer a publication from an audit alone.
    window.aliceLivePublicationProof = slots.status === "fulfilled" && listings.status === "fulfilled"
      ? {day, slots: slots.value, listings: listings.value, readAt: Date.now()} : null;
    const formatter = new Intl.DateTimeFormat("it-IT", {timeZone:"Europe/Rome", hour:"2-digit", minute:"2-digit", second:"2-digit"});
    for (const [slot, id] of [["09:30","catalog08"],["15:30","catalog15"]]) {
      const line = document.getElementById(id);
      if (!line) continue;
      const row = timing.status === "fulfilled" && timing.value.find(x => x.slot === slot);
      line.hidden = !row?.started_at;
      if (!line.hidden) {
        const progress = row.finished_at ? "terminata" : "in corso";
        line.textContent = "Ricerca preliminare catalogo alle " + formatter.format(new Date(row.started_at)) +
          " · " + progress + " · " + row.processed + "/" + row.sources + " esiti (" +
          row.attempted + " richieste) · " + row.unavailable +
          " indisponibili";
        const worker = slots.status === "fulfilled" && slots.value.find(x => x.slot === slot)?.run?.priorityWorker;
        if (worker) {
          const coordinated = slots.status === "fulfilled" && slots.value.find(x => x.slot === slot)?.run?.coordination;
          if (coordinated) {
            const li = coordinated.portals?.LinkedIn;
            const indeed = coordinated.portals?.Indeed;
            line.textContent += " · LinkedIn " + (li?.successful ?? 0) + "/" + (li?.planned ?? 0) +
              (indeed ? " · Indeed " + (indeed?.connector?.queriesSucceeded > 0 ? "API " + indeed.connector.queriesSucceeded + "/" + indeed.connector.queriesPlanned + " · " + indeed.connector.entriesRead + " annunci letti · " + indeed.connector.published + " pubblicati" : indeed?.connector?.status === "failed" || indeed?.connector?.status === "unavailable" ? "API indisponibile" : "API in attesa") : "") +
              " · " + coordinated.detailsAttempted + "/" + coordinated.detailsTotal + " annunci controllati · " +
              coordinated.published + " pubblicati";
          } else line.textContent += " · Ricerche dirette: " + worker.searchesAttempted + "/" +
            worker.searchesTotal + " ricerche dirette · " + worker.detailsAttempted + "/" +
            worker.detailsTotal + " annunci controllati · " + worker.published + " pubblicati";
        } else {
          line.textContent += " · annunci da verificare";
        }
      }
    }
    const result = {...payload};
    const directJobs = [];
    if (listings.status === "fulfilled" && listings.value.length) {
      const jobs = [...(payload.jobs || [])];
      const key = value => {
        try {
          const u = new URL(value);
          if (/(^|\.)indeed\.com$/.test(u.hostname)) {
            const jk = u.searchParams.get("jk") || u.searchParams.get("vjk");
            if (jk) return "indeed:" + jk;
          }
          u.hash = "";
          for (const k of [...u.searchParams.keys()]) {
            if (/^(utm_|source$|from$|trackingid$|refid$|trk$)/i.test(k)) u.searchParams.delete(k);
          }
          u.searchParams.sort();
          return u.href.replace(/\/$/, "");
        } catch { return String(value || ""); }
      };
      const byId = new Map(jobs.map((j, i) => [j.id, i]));
      const urls = new Set(jobs.map(j => key(j.url)));
      for (const {job} of listings.value) {
        if (byId.has(job.id)) {
          const i = byId.get(job.id);
          if ((Date.parse(job.verifiedAt) || 0) >= (Date.parse(jobs[i].verifiedAt) || 0)) {
            jobs[i] = {...jobs[i], ...job};
          }
          directJobs.push(job);
          continue;
        }
        if (urls.has(key(job.url))) continue;
        jobs.push(job);
        directJobs.push(job);
        byId.set(job.id, jobs.length - 1);
        urls.add(key(job.url));
      }
      result.jobs = jobs;
    }
    if (slots.status === "fulfilled" && slots.value.length) {
      const runs = {...(payload.audit?.date === day ? payload.audit.runs : {})};
      for (const {slot,run} of slots.value) {
        const primary = runs[slot];
        const newListings = directJobs.filter(j => {
          if (j.date !== day) return false;
          if (j.firstSeenRun === slot) return true;
          const dt = new Date(j.firstSeenRun);
          return !Number.isNaN(dt.getTime()) && new Intl.DateTimeFormat("en-GB",{timeZone:"Europe/Rome",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(dt) === slot;
        }).length;
        // A missing heartbeat must never leave the scheduled slot running forever.
        const liveState = ["running","in_progress","queued"].includes(run.status);
        const heartbeat = Date.parse(run.heartbeatAt || run.updatedAt || run.lastProgressAt || run.startedAt || run.scheduledFor || "");
        const stale = liveState && Number.isFinite(heartbeat) && Date.now()-heartbeat > 90*60*1000;
        if(stale){
          if(["complete","partial"].includes(primary?.status) && primary.completedAt){
            runs[slot]={...primary,staleWorker:true,recoveryRequired:true};
          }else{
            runs[slot]={...run,status:"interrupted",recoveryRequired:true};
          }
          continue;
        }
        // Keep a verified publication record for the exact same execution.
        if(primary?.publication?.verified===true && primary.completedAt===run.completedAt && primary.status===run.status){
          runs[slot]={...run,publication:primary.publication};
          continue;
        }
        // Coordinated slot is the authoritative live audit, including running states.
        // Keep counts of direct, indexed and blocked sources separate.
        if (run.coordinationVersion >= 1) {
          runs[slot] = {...run,
            queriesRun: run.coordinatedQueries ?? run.queriesRun,
            newJobs: Math.max(newListings, Number(run.newJobs || 0), Number(run.coordination?.published || 0) + Number(run.coordination?.indeedPublished || 0))
          };
          continue;
        }
        // A user-requested replacement scan supersedes the earlier slot record,
        // even when the former had a higher adapter count. Never claim full coverage.
        if (run.supersedesScheduled === true && ['partial','complete'].includes(run.status)) {
          runs[slot] = {...run, newJobs: listings.status === 'fulfilled' ? newListings : run.newJobs};
          continue;
        }
        // An explicitly requested rescan replaces the scheduled slot audit with
        // its real completion time and result; older counters must not be added.
        if (run.replacesScheduledSlot === slot || run.supersedesScheduled === true) {
          runs[slot] = {...run, newJobs: listings.status === "fulfilled" ? newListings : run.newJobs};
          continue;
        }
        if (["complete","partial"].includes(run.status) &&
            ["complete","partial"].includes(primary?.status) && primary.engine !== run.engine) {
          // A two-ATS scan is supplementary, not part of national coverage.
          const inspected = Number(primary.specificJobPagesOpened || 0)>0 ||
            Number(primary.universalDetailGate?.candidatePagesAttempted || 0)>0;
          if (inspected) {
            runs[slot] = {...primary, supplementalScan: {
              engine:run.engine, sourcesChecked:run.sourcesChecked || [],
              queriesRun:run.queriesRun || 0, status:run.status,
              completedAt:run.completedAt || null
            }};
            continue;
          }
        }
        if (rank(run) > rank(runs[slot]) ||
           (rank(run) === rank(runs[slot]) && run.sourcesExplored > (runs[slot]?.sourcesExplored ?? 0))) {
          runs[slot] = listings.status === "fulfilled" && run.status === "partial" ? {...run,newJobs:newListings} : run;
        }
      }
      result.audit = {date:day, runs};
    }
    return result;
  };
})();
