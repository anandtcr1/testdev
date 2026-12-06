import { Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { Account } from "./pages/Account";
import { Dashboard } from "./pages/Dashboard";
import { Detail } from "./pages/Detail";
import { Results } from "./pages/Results";
import { Review } from "./pages/Review";
import { Upload } from "./pages/Upload";
import { Users } from "./pages/Users";

export function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Dashboard />} />
        <Route path="images" element={<Results />} />
        <Route path="images/:id" element={<Detail />} />
        <Route path="review" element={<Review />} />
        <Route path="upload" element={<Upload />} />
        <Route path="users" element={<Users />} />
        <Route path="account" element={<Account />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
