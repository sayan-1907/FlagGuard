import { Router, Request, Response } from "express";

export interface UserProfileResponse {
  id: string;
  email: string;
  fullName: string;
  plan: string;
}

export const router = Router();

router.get("/v1/users/:id", async (req: Request, res: Response) => {
  const payload: UserProfileResponse = {
    id: req.params.id,
    email: "user@example.com",
    fullName: "Demo User",
    plan: "free",
  };
  return res.status(200).json(payload);
});

