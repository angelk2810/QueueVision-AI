import { useEffect, useState, useMemo } from "react";
import { io } from "socket.io-client";
import { FaMapMarkerAlt, FaSignOutAlt, FaClock, FaUsers, FaChartLine, FaHeartbeat, FaInfoCircle, FaArrowUp, FaDownload, FaDesktop, FaCodeBranch } from "react-icons/fa";
import { LineChart, Line, BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, Legend, CartesianGrid } from "recharts";

function App() {
  const [locations, setLocations] = useState({});
  const [selected, setSelected] = useState(null);
  const [history, setHistory] = useState({});
  const [globalAlerts, setGlobalAlerts] = useState([]);
  const [uiMode, setUiMode] = useState("operator"); // "operator" or "debug"

  useEffect(() => {
    // 1. Fetch initial locations
    fetch("http://localhost:5000/api/locations")
      .then((res) => res.json())
      .then((data) => {
        const initialLocations = {};
        const initialHistory = {};
        data.forEach((loc) => {
          initialLocations[loc.name] = {
            location: loc.name, total_count: 0, queue_length: 0, serving_count: 0, 
            avg_wait: 0, max_wait: 0, arrival_rate: 0, service_rate: 0, utilization: 0,
            throughput: 0, abandoned: 0, health_score: { score: 100, category: "Excellent", reasons: [] },
            formation: "Scattered", queue_table: [], events: []
          };
          initialHistory[loc.name] = [];
        });
        setLocations((prev) => ({ ...initialLocations, ...prev }));
        setHistory(initialHistory);
        if (data.length > 0 && !selected) setSelected(data[0].name);
      })
      .catch((err) => console.error(err));

    // 2. Fetch initial mode
    fetch("http://localhost:5000/api/mode")
      .then(res => res.json())
      .then(data => {
        if (data.mode) setUiMode(data.mode);
      })
      .catch(err => console.error(err));

    const socket = io("http://localhost:5000");

    socket.on("aiUpdate", (data) => {
      setLocations((prev) => {
        const prevLoc = prev[data.location] || {};
        const newFrame = data.frame_normal || prevLoc.frame_normal;
        return {
          ...prev,
          [data.location]: { ...prevLoc, ...data, frame_normal: newFrame }
        };
      });

      setHistory((prev) => {
        const locHistory = prev[data.location] || [];
        const newPoint = { 
          time: new Date().toLocaleTimeString([], {hour: '2-digit', minute:'2-digit', second:'2-digit'}),
          queue: data.queue_length, 
          wait: data.avg_wait,
          utilization: data.utilization
        };
        return {
          ...prev,
          [data.location]: [...locHistory.slice(-30), newPoint]
        };
      });
    });

    socket.on("aiAlert", (alert) => {
      setGlobalAlerts((prev) => {
        const newAlerts = [alert, ...prev];
        return newAlerts.slice(0, 15);
      });
    });

    socket.on("modeChanged", (data) => {
      setUiMode(data.mode);
    });

    return () => socket.disconnect();
  }, []);

  const toggleMode = () => {
    const newMode = uiMode === "operator" ? "debug" : "operator";
    fetch("http://localhost:5000/api/ai/mode", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: newMode })
    });
  };

  const getHealthColor = (score) => {
    if (score >= 75) return "var(--success)";
    if (score >= 50) return "var(--warning)";
    return "var(--danger)";
  };

  const logout = () => {
    localStorage.removeItem("token");
    window.location.href = "/";
  };

  const formatTime = (seconds) => {
    if (seconds == null || isNaN(seconds)) return "0s";
    const m = Math.floor(seconds / 60);
    const s = Math.floor(seconds % 60);
    return m > 0 ? `${m}m ${s}s` : `${s}s`;
  };

  const exportCSV = () => {
    if (!selectedData || !selectedData.queue_table) return;
    const headers = ["ID", "Position", "State", "Wait Time (s)", "Speed", "Dist to Service", "Confidence"];
    const rows = selectedData.queue_table.map(r => [
      r.id, r.position, r.state, r.wait, r.speed, r.dist, r.conf
    ]);
    const csvContent = "data:text/csv;charset=utf-8," + [headers.join(","), ...rows.map(e => e.join(","))].join("\n");
    const encodedUri = encodeURI(csvContent);
    const link = document.createElement("a");
    link.setAttribute("href", encodedUri);
    link.setAttribute("download", `queue_export_${selected}.csv`);
    document.body.appendChild(link);
    link.click();
    link.remove();
  };

  const selectedData = locations[selected];
  const chartData = history[selected] || [];
  
  // Calculate longest wait time from current queue members
  const currentLongestWait = selectedData?.queue_table?.reduce((max, person) => Math.max(max, person.wait || 0), 0) || 0;

  return (
    <div className={`dashboard-container ${uiMode}-mode`}>
      <div className="sidebar glass-panel">
        <div className="sidebar-header">
          <h2 className="gradient-text">QueueVision</h2>
          <p className="subtitle">Enterprise Operations</p>
        </div>
        <div className="location-list">
          {Object.values(locations).map((loc) => (
            <div
              key={loc.location}
              onClick={() => setSelected(loc.location)}
              className={`location-item ${selected === loc.location ? "active" : ""}`}
            >
              <div className="loc-icon"><FaMapMarkerAlt /></div>
              <div className="loc-info">
                <span className="loc-name">{loc.location}</span>
              </div>
            </div>
          ))}
        </div>
        
        <div className="global-alerts">
          <h3>Operations Log</h3>
          <div className="alerts-container">
            {globalAlerts.map((alt, idx) => (
              <div key={idx} className="alert-toast">
                <span className="alert-time">{alt.time}</span>
                <span className="alert-msg">{alt.message}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="main-content">
        <div className="topbar glass-panel">
          <div className={`mode-toggle-wrapper ${uiMode}`} onClick={toggleMode}>
             <div className="mode-pill">
               {uiMode === "operator" ? <FaDesktop className="mode-icon active-op" /> : <FaCodeBranch className="mode-icon active-db" />}
               <span className="mode-label">{uiMode === "operator" ? "OPERATOR MODE" : "DEBUG MODE"}</span>
             </div>
          </div>
          <div className="top-actions">
            <button onClick={exportCSV} className="btn-action"><FaDownload /> Export</button>
            <button onClick={logout} className="btn-logout"><FaSignOutAlt /> Exit</button>
          </div>
        </div>

        {selectedData ? (
          <div className="dashboard-grid">
            
            <div className="header-card glass-panel">
              <div className="header-info">
                <h2>{selectedData.location}</h2>
              </div>
              <div className="health-badge" style={{ borderColor: getHealthColor(selectedData.health_score?.score) }} title={selectedData.health_score?.reasons?.join('\n')}>
                <div className="pulse-dot" style={{backgroundColor: getHealthColor(selectedData.health_score?.score)}}></div>
                <span style={{color: getHealthColor(selectedData.health_score?.score)}}>STATUS: {selectedData.health_score?.category.toUpperCase()}</span>
              </div>
            </div>

            {/* OPERATIONAL METRICS (Always visible) */}
            <div className="kpi-grid">
              <div className="kpi-card glass-panel">
                <FaUsers className="kpi-icon" style={{color: '#8b5cf6', background: 'rgba(139, 92, 246, 0.15)'}}/>
                <div className="kpi-data">
                  <span className="kpi-value">{selectedData.queue_length}</span>
                  <span className="kpi-label">Waiting in Line</span>
                </div>
              </div>
              <div className="kpi-card glass-panel">
                <FaArrowUp className="kpi-icon" style={{color: '#10b981', background: 'rgba(16, 185, 129, 0.15)'}}/>
                <div className="kpi-data">
                  <span className="kpi-value">{selectedData.serving_count}</span>
                  <span className="kpi-label">Currently Serving</span>
                </div>
              </div>
              <div className="kpi-card glass-panel">
                <FaClock className="kpi-icon" style={{color: '#3b82f6', background: 'rgba(59, 130, 246, 0.15)'}}/>
                <div className="kpi-data">
                  <span className="kpi-value">{formatTime(selectedData.avg_wait)}</span>
                  <span className="kpi-label">Average Wait</span>
                </div>
              </div>
              <div className="kpi-card glass-panel">
                <FaHeartbeat className="kpi-icon" style={{color: '#f59e0b', background: 'rgba(245, 158, 11, 0.15)'}}/>
                <div className="kpi-data">
                  <span className="kpi-value">{formatTime(currentLongestWait)}</span>
                  <span className="kpi-label">Longest Wait (Current)</span>
                </div>
              </div>
            </div>

            <div className="middle-section">
              <div className="left-content">
                <div className="video-card glass-panel">
                  <div className="card-header">
                    <h3>Live Camera Feed</h3>
                    <span className="live-indicator"><span className="dot"></span>LIVE</span>
                  </div>
                  <div className="video-container">
                    {selectedData.frame_normal ? (
                      <img src={`data:image/jpeg;base64,${selectedData.frame_normal}`} alt="Live Stream" />
                    ) : (
                      <div className="video-placeholder"><div className="loader"></div><p>Connecting to Video Source...</p></div>
                    )}
                  </div>
                </div>
              </div>

              <div className="right-panel">
                <div className="queue-table-card glass-panel">
                  <h3>Customer Queue Line</h3>
                  <div className="table-responsive">
                    <table className="queue-table">
                      <thead>
                        <tr>
                          <th>Position</th>
                          <th>Status</th>
                          <th>Wait Time</th>
                          {uiMode === "debug" && <th>Tracking ID</th>}
                          {uiMode === "debug" && <th>AI Conf</th>}
                          {uiMode === "debug" && <th>Velocity</th>}
                        </tr>
                      </thead>
                      <tbody>
                        {selectedData.queue_table && selectedData.queue_table.length > 0 ? (
                          selectedData.queue_table.map((row, index) => (
                            <tr key={index}>
                              <td>{row.position > 0 ? `#${row.position}` : "At Counter"}</td>
                              <td><span className={`status-pill ${row.state?.toLowerCase()}`}>{row.state === "WAITING" ? "WAIT" : row.state === "ADVANCING" ? "MOVE" : row.state === "SERVING" ? "SERV" : row.state}</span></td>
                              <td className="wait-time-cell">{formatTime(row.wait)}</td>
                              {uiMode === "debug" && <td>#{row.id}</td>}
                              {uiMode === "debug" && <td>{row.conf ? (row.conf * 100).toFixed(0) + '%' : '-'}</td>}
                              {uiMode === "debug" && <td>{row.speed} px/f</td>}
                            </tr>
                          ))
                        ) : (
                          <tr><td colSpan={uiMode === "debug" ? 6 : 3} className="empty-table">No customers waiting</td></tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            </div>

            {/* DEBUG / ANALYTICS PANEL */}
            {uiMode === "debug" && (
              <div className="analytics-panel glass-panel mt-4">
                <div className="analytics-header">
                  <h3><FaChartLine style={{marginRight: '8px'}} /> Engineering Diagnostics & Advanced Analytics</h3>
                  <div className="formation-badge">Formation Score: {selectedData.formation}</div>
                </div>
                
                <div className="analytics-kpis">
                  <div className="stat-box">
                    <span className="stat-label">Arrival Rate</span>
                    <span className="stat-value">{selectedData.arrival_rate}/m</span>
                  </div>
                  <div className="stat-box">
                    <span className="stat-label">Service Rate</span>
                    <span className="stat-value">{selectedData.service_rate}/m</span>
                  </div>
                  <div className="stat-box">
                    <span className="stat-label">Total Processed</span>
                    <span className="stat-value">{selectedData.throughput}</span>
                  </div>
                  <div className="stat-box">
                    <span className="stat-label">Total Abandoned</span>
                    <span className="stat-value">{selectedData.abandoned}</span>
                  </div>
                  <div className="stat-box">
                    <span className="stat-label">System Utilization</span>
                    <span className="stat-value">{selectedData.utilization.toFixed(2)}x</span>
                  </div>
                </div>

                <div className="chart-container-large">
                  <ResponsiveContainer width="100%" height={250}>
                    <LineChart data={chartData}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#2d3348" />
                      <XAxis dataKey="time" stroke="#94a3b8" tick={{fontSize: 10}} />
                      <YAxis stroke="#94a3b8" tick={{fontSize: 10}} />
                      <Tooltip contentStyle={{backgroundColor: '#141824', borderColor: '#2d3348', color: '#fff'}} />
                      <Legend wrapperStyle={{fontSize: '12px'}} />
                      <Line type="monotone" dataKey="queue" name="Queue Length" stroke="#8b5cf6" strokeWidth={2} dot={false} />
                      <Line type="monotone" dataKey="utilization" name="Utilization Trend" stroke="#f59e0b" strokeWidth={2} dot={false} />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>
            )}

          </div>
        ) : (
          <div className="empty-state glass-panel">
            <h2>QueueVision Operating System</h2>
            <p>Please select a counter gateway to monitor live operations.</p>
          </div>
        )}
      </div>
    </div>
  );
}

export default App;
