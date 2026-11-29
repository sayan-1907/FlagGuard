import React from "react";

export interface WelcomeBannerProps {
  subtitle: string;
}

export const WelcomeBanner: React.FC<WelcomeBannerProps> = ({ subtitle }) => {
  return (
    <div className="rounded border p-3 text-sm">
      <span>Welcom to DemoShop — {subtitle}</span>
    </div>
  );
};

