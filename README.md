# 🤖 Crowd-Intelligence (QueueIntelligence)

## 📖 Short Description
An intelligent, real-time crowd monitoring and queue management system that leverages Computer Vision and AI to analyze crowd density, detect queues, and provide actionable insights.

## 🎯 Problem Statement
Managing large crowds and queues in public spaces (airports, malls, events) is challenging. Inefficient queue management leads to customer dissatisfaction, safety risks, and operational bottlenecks. Traditional monitoring relies on manual observation, which is slow and prone to errors.

## 💡 Solution Overview
Crowd-Intelligence uses advanced AI and Computer Vision to automate crowd monitoring. It processes video feeds in real-time to detect people, analyze queue lengths, and estimate waiting times. The insights are presented on a sleek dashboard, allowing administrators to make data-driven decisions instantly.

## ✨ Key Features
- **Real-time Crowd Detection:** Accurately identify and count individuals in specific zones.
- **Queue Analytics:** Monitor queue lengths, wait times, and throughput.
- **Interactive Dashboard:** Visualize live data and historical trends in an intuitive UI.
- **Automated Alerts:** Get notified when queues exceed acceptable thresholds.
- **Scalable Architecture:** Seamlessly integrates with multiple camera feeds.

## 🛠️ Technology Stack
| Category | Technologies |
| --- | --- |
| **Frontend** | React, CSS3, Modern UI Libraries |
| **Backend** | Node.js, Express.js |
| **AI/ML Engine** | Python, OpenCV, Deep Learning frameworks |
| **Communication** | REST APIs, WebSockets |

## 🏗️ System Architecture
<details>
<summary>Click to expand</summary>
The system consists of three main components:
1. **AI Engine (Python):** Ingests video streams, processes frames using computer vision, and outputs analytics data.
2. **Backend Server (Node.js):** Acts as the central hub, managing data from the AI engine and serving APIs to the frontend.
3. **Client Dashboard (React):** Consumes the backend APIs to display real-time analytics to end-users.
</details>

## 📁 Project Folder Structure
```text
Crowd-Intelligence/
├── ai-crowd-engine/         # Python-based Computer Vision & AI pipeline
├── crowd-monitoring-server/ # Node.js backend API and WebSocket server
├── crowd-monitoring-client/ # React frontend application
├── docs/                    # Project documentation
└── Videos/                  # Sample video feeds for testing
```

## 🚀 Installation Instructions
1. **Clone the repository:**
   ```bash
   git clone <repository-url>
   cd Crowd-Intelligence
   ```
2. **Setup the AI Engine:**
   ```bash
   cd ai-crowd-engine
   pip install -r requirements.txt
   ```
3. **Setup the Server:**
   ```bash
   cd ../crowd-monitoring-server
   npm install
   ```
4. **Setup the Client:**
   ```bash
   cd ../crowd-monitoring-client
   npm install
   ```

## 🏃 How to Run
1. **Start the AI Engine:**
   ```bash
   cd ai-crowd-engine
   python main.py # or the respective entry point
   ```
2. **Start the Backend Server:**
   ```bash
   cd crowd-monitoring-server
   npm start
   ```
3. **Start the Frontend Client:**
   ```bash
   cd crowd-monitoring-client
   npm start
   ```

## 📸 Screenshots
*(Note: Screenshots are currently placeholders and will be updated.)*
- ![Dashboard Placeholder](https://via.placeholder.com/800x400?text=Dashboard+Overview)
- ![Analytics Placeholder](https://via.placeholder.com/800x400?text=Queue+Analytics)

## 🔮 Future Enhancements
- Integration with edge devices for distributed processing.
- Predictive analytics to forecast peak times.
- Mobile application for on-the-go monitoring.

## 👥 Team Members
- [Your Name / Team Members]

## 🙏 Acknowledgements
A special thanks to **HackZen '26 organized by Creozen** for providing the platform and inspiration to build this project!

## 📄 License
This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
