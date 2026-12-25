# OCI 资源纳管（import 现有）。只覆盖安全列表（KubeSpan/Tailscale 规则所在）。
terraform {
  required_version = ">= 1.17.0"
  required_providers {
    oci  = {
      source = "oracle/oci"
      version = "~> 6.0"
    }
  }
}

variable "tenancy_ocid" {
  type = string
}
variable "user_ocid" {
  type = string
}
variable "fingerprint" {
  type = string
}
variable "private_key_path" {
  type = string
}
variable "compartment_ocid" {
  type = string
}
variable "vcn_id" {
  type = string
}
variable "private_key" {
  type = string
  sensitive = true
  default = ""
}

variable "region" {
  type = string
  default = "ap-tokyo-1"
}

provider "oci" {
  tenancy_ocid = var.tenancy_ocid
  user_ocid = var.user_ocid
  fingerprint = var.fingerprint
  private_key_path = var.private_key_path
  private_key = var.private_key != "" ? var.private_key : null
  region = var.region
}

resource "oci_core_security_list" "poc" {
  compartment_id = var.compartment_ocid
  vcn_id = var.vcn_id
  display_name = "Default Security List for vcn-xyc"

  ingress_security_rules {
    description = "ops-egress-only"
    protocol = "6"
    source = "223.104.83.84/32"
    source_type = "CIDR_BLOCK"
    stateless = false
    tcp_options {
      min    = 22
      max    = 22
    }
  }
  ingress_security_rules {
    description = "nginx-relay"
    protocol = "6"
    source = "0.0.0.0/0"
    source_type = "CIDR_BLOCK"
    stateless = false
    tcp_options {
      min    = 443
      max    = 443
    }
  }
  ingress_security_rules {
    description = "tailscale-direct"
    protocol = "17"
    source = "0.0.0.0/0"
    source_type = "CIDR_BLOCK"
    stateless = false
    udp_options {
      min    = 41641
      max    = 41641
    }
  }
  ingress_security_rules {
    description = "icmp"
    protocol = "1"
    source = "0.0.0.0/0"
    source_type = "CIDR_BLOCK"
    stateless = false
  }
  ingress_security_rules {
    description = "TEMP edge bootstrap, remove after"
    protocol = "6"
    source = "121.37.127.182/32"
    source_type = "CIDR_BLOCK"
    stateless = false
    tcp_options {
      min    = 22
      max    = 22
    }
  }
  ingress_security_rules {
    description = "kubespan-huawei"
    protocol = "17"
    source = "121.37.127.178/32"
    source_type = "CIDR_BLOCK"
    stateless = false
    udp_options {
      min    = 51820
      max    = 51820
    }
  }
  ingress_security_rules {
    description = "kubelet-huawei"
    protocol = "6"
    source = "121.37.127.178/32"
    source_type = "CIDR_BLOCK"
    stateless = false
    tcp_options {
      min    = 10250
      max    = 10250
    }
  }
  ingress_security_rules {
    description = "icmp-huawei"
    protocol = "1"
    source = "121.37.127.178/32"
    source_type = "CIDR_BLOCK"
    stateless = false
  }
  ingress_security_rules {
    description = "talos-api-mgmt-1"
    protocol = "6"
    source = "121.37.127.182/32"
    source_type = "CIDR_BLOCK"
    stateless = false
    tcp_options {
      min    = 50000
      max    = 50000
    }
  }
  ingress_security_rules {
    description = "talos-api-mgmt-2"
    protocol = "6"
    source = "139.159.149.22/32"
    source_type = "CIDR_BLOCK"
    stateless = false
    tcp_options {
      min    = 50000
      max    = 50000
    }
  }
  ingress_security_rules {
    description = "dhcp-vcn"
    protocol = "17"
    source = "10.0.0.0/24"
    source_type = "CIDR_BLOCK"
    stateless = false
    udp_options {
      min    = 67
      max    = 68
    }
  }
  egress_security_rules {
    protocol = "all"
    destination = "0.0.0.0/0"
    destination_type = "CIDR_BLOCK"
    stateless = false
  }
  egress_security_rules {
    protocol = "all"
    destination = "::/0"
    destination_type = "CIDR_BLOCK"
    stateless = false
  }
}

import {
  to = oci_core_security_list.poc
  id = "ocid1.securitylist.oc1.ap-tokyo-1.aaaaaaaavuqilwikuthemakumjdreic5hgha3ji2copu4lswogi25fzqlwea"
}

resource "oci_core_instance" "poc" {
  availability_domain = "NhMH:AP-TOKYO-1-AD-1"
  compartment_id = var.compartment_ocid
  shape = "VM.Standard.E2.1.Micro"
  display_name = "vm-edge-talos"
}

import {
  to = oci_core_instance.poc
  id = "ocid1.instance.oc1.ap-tokyo-1.anxhiljrrk7og6qcrjql6a37bcupri5rhak3pcq745cfti3twknwbpweukcq"
}
