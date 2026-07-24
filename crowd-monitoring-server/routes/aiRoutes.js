const express = require("express");
const router = express.Router();

let currentMode = "operator";

router.get("/mode", (req, res) => {
  res.json({ mode: currentMode });
});

router.post("/mode", (req, res) => {
  const { mode } = req.body;
  if (mode === "operator" || mode === "debug") {
    currentMode = mode;
    const io = req.app.get("io");
    io.emit("modeChanged", { mode: currentMode });
    console.log(`[BACKEND] Mode changed to: ${currentMode}`);
    res.json({ success: true, mode: currentMode });
  } else {
    res.status(400).json({ error: "Invalid mode" });
  }
});

router.post("/crowd-data", (req, res) => {
  const data = req.body;
  const hs = data.health_score || {};
  const healthScore = typeof hs === 'object' ? hs.score : hs;
  const healthCat   = typeof hs === 'object' ? hs.category : 'Unknown';

  const hasFrame = data.frame_normal ? `YES (${Math.round(data.frame_normal.length / 1024)}KB)` : 'NO';
  console.log(`[BACKEND] ${data.location}: Arr: ${data.arrival_rate}/m | Q: ${data.queue_length} | Wait: ${data.avg_wait}s | Frame: ${hasFrame}`);

  const io = req.app.get("io");
  io.emit("aiUpdate", data);

  // Alert Engine
  const alerts = [];
  
  if (healthScore !== undefined && healthScore < 25) {
    alerts.push(`🚨 CRITICAL: Health Score plummeted to ${healthScore} at ${data.location}`);
  }
  
  if (data.queue_length > 10) { // Max capacity threshold
    alerts.push(`⚠️ QUEUE OVERFLOW: Length reached ${data.queue_length} persons`);
  }
  
  if (data.avg_wait > 300) { // 5 minutes critical
    alerts.push(`⚠️ WAIT TIME CRITICAL: Average wait exceeded 5 minutes`);
  }
  
  if (data.arrival_rate > 0 && data.service_rate < 0.5) {
    alerts.push(`⚠️ SERVICE SLOW: Throughput dropping while arrivals continue`);
  }
  
  if (data.utilization > 1.2) {
    alerts.push(`⚠️ ABNORMAL GROWTH: Utilization is ${data.utilization.toFixed(2)}x capacity`);
  }
  
  if (data.abandoned > 5) {
    alerts.push(`⚠️ ABANDONMENT SURGE: Total abandoned reached ${data.abandoned}`);
  }

  alerts.forEach(msg => {
    io.emit("aiAlert", {
      location: data.location,
      message: msg,
      time: new Date().toLocaleTimeString()
    });
  });

  res.json({ success: true });
});

module.exports = router;
