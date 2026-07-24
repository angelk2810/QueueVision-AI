/* 
 * DEPRECATED: Legacy Crowd Intelligence Authentication Flow
 * This routing component is currently disabled for the hackathon demo to allow direct access.
 * It is preserved here so JWT token verification can be easily restored if needed.
 */
import { Navigate } from "react-router-dom";

function PrivateRoute({ children }) {
  const token = localStorage.getItem("token");
  return token ? children : <Navigate to="/" />;
}

export default PrivateRoute;
