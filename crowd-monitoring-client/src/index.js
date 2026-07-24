import React from "react";
import ReactDOM from "react-dom/client";
import "./index.css";
import { BrowserRouter, Routes, Route } from "react-router-dom";

import App from "./App";
// Deprecated Legacy Imports (Crowd Intelligence Authentication)
// import Login from "./pages/Login";
// import Dashboard from "./pages/Dashboard";
// import PrivateRoute from "./components/PrivateRoute";

const root = ReactDOM.createRoot(document.getElementById("root"));

root.render(
  <BrowserRouter>
    <Routes>
      {/* Main QueueVision AI Entry Point */}
      <Route path="/" element={<App />} />
      
      {/* 
        Legacy Routes Preserved for Future Auth Restoration 
        <Route path="/login" element={<Login />} />
        <Route path="/dashboard" element={<PrivateRoute><Dashboard /></PrivateRoute>} />
      */}
    </Routes>
  </BrowserRouter>
);
