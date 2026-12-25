# 华为云资源纳管（import 现有，不改动现状）。
# 只覆盖 POC 里「手工敲过、重建会丢」的资源：VPC / 安全组 / KubeSpan 入站规则。
terraform {
  required_version = ">= 1.17.0"
  required_providers {
    huaweicloud = {
      source = "huaweicloud/huaweicloud"
      version = "~> 1.70"
    }
  }
}

variable "region" {
  type = string
  default = "cn-north-9"
}

variable "ak" {
  type = string
  sensitive = true
  default = ""
}

variable "sk" {
  type = string
  sensitive = true
  default = ""
}

provider "huaweicloud" {
  region = var.region
  access_key = var.ak
  secret_key = var.sk
}

resource "huaweicloud_vpc" "poc" {
  name = "vpc-default"
  cidr = "192.168.0.0/16"
  description = "vpc-default"
}

resource "huaweicloud_networking_secgroup" "poc" {
  name = "default"
  description = "Default security group"
}

# 这条就是本次手工加的 KubeSpan 入站规则；纳管后重建/换 IP 只改 PR。
resource "huaweicloud_networking_secgroup_rule" "kubespan_oci" {
  security_group_id = "bdc71f16-858c-4c30-aadc-2cc4a200c1c8"
  direction = "ingress"
  ethertype = "IPv4"
  protocol = "udp"
  ports = "51820"
  remote_ip_prefix = "129.203.168.107/32"
  description = "kubespan-oci-talos4"
}

import {
  to = huaweicloud_vpc.poc
  id = "ab64784e-1fd6-49c8-a693-0b317169496c"
}

import {
  to = huaweicloud_networking_secgroup.poc
  id = "bdc71f16-858c-4c30-aadc-2cc4a200c1c8"
}

import {
  to = huaweicloud_networking_secgroup_rule.kubespan_oci
  id = "63d9a1d5-917d-48d7-8de7-7da1c5e67170"
}

resource "huaweicloud_compute_instance" "poc" {
  name = "ecs-ies-EulerOS-xieyuchneg"
  image_id = "798dd69f-aba4-491b-a0db-53134b66f0c8"
  flavor_id = "c6.4xlarge.4"
  availability_zone = "cn-north-9-ies-dmxnz"
  security_groups = ["default"]

  lifecycle {
    ignore_changes = [delete_eip_on_termination, stop_before_destroy]
  }


  network {
    uuid = "3332602e-ed34-4ecf-908e-21fac04f7386"
  }
}

resource "huaweicloud_vpc_eip" "poc" {
  publicip {
    type = "5_cn-north-9-ies-dmxnz"
  }
  bandwidth {
    name = "ies-bandwidth-cn-north-9-ies-dmxnz"
    size = 100
    share_type = "WHOLE"
  }
}

import {
  to = huaweicloud_compute_instance.poc
  id = "58fc2143-cf32-4b88-9f03-09f944ac45de"
}

import {
  to = huaweicloud_vpc_eip.poc
  id = "188d20c0-efcb-4cab-95f2-1cb6d4307321"
}
