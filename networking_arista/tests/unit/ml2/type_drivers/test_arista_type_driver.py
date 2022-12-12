# Copyright (c) 2016 OpenStack Foundation
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
# implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import mock
from mock import patch
from neutron_lib import constants as n_const
from neutron_lib import context
from neutron_lib.db import api as db_api
from neutron_lib.plugins.ml2 import api
from oslo_config import cfg

from neutron.db.models.plugins.ml2 import vlanallocation
from neutron.plugins.ml2.drivers import type_vlan
from neutron.tests.unit.plugins.ml2.drivers import test_helpers
from neutron.tests.unit import testlib_api

import networking_arista.common.exceptions as exc
from networking_arista.ml2.type_drivers.driver_helpers import VlanSyncService
from networking_arista.ml2.type_drivers.type_arista_vlan \
    import AristaVlanTypeDriver
import networking_arista.tests.unit.utils as utils


EAPI_SEND_FUNC = ('networking_arista.ml2.rpc.arista_eapi.AristaRPCWrapperEapi'
                  '._send_eapi_req')


class AristaTypeDriverTest(testlib_api.SqlTestCase):

    def setUp(self):
        super(AristaTypeDriverTest, self).setUp()
        utils.setup_arista_wrapper_config(cfg)

    @patch(EAPI_SEND_FUNC)
    def test_initialize_type_driver(self, mock_send_eapi_req):
        type_driver = AristaVlanTypeDriver()
        type_driver.sync_service._force_sync = False
        type_driver.sync_service._vlan_assignment_uuid = {'uuid': 1}
        type_driver.sync_service._rpc = mock.MagicMock()
        rpc = type_driver.sync_service._rpc
        rpc.get_vlan_assignment_uuid.return_value = {'uuid': 1}
        type_driver.initialize()

        cmds = ['show openstack agent uuid',
                'show openstack resource-pool vlan region RegionOne uuid']

        calls = [mock.call(cmds=[cmd], commands_to_log=[cmd])
                 for cmd in cmds]
        mock_send_eapi_req.assert_has_calls(calls)
        type_driver.timer.cancel()


class AristaTypeDriverHelpersTest(test_helpers.HelpersTest):

    def setUp(self):
        utils.setup_arista_wrapper_config(cfg)
        super(AristaTypeDriverHelpersTest, self).setUp()
        self.driver = AristaVlanTypeDriver()
        self.driver.network_vlan_ranges = test_helpers.NETWORK_VLAN_RANGES

    def test_allocate_specific_allocated_segment_outside_pools(self):
        # Invalid test case for Arista type driver because the first
        # allocate fails with VlanUnavailable
        pass

    def test_allocate_specific_unallocated_segment_outside_pools(self):
        expected = dict(physical_network=test_helpers.TENANT_NET,
                        vlan_id=test_helpers.VLAN_OUTSIDE)
        self.assertRaises(exc.VlanUnavailable,
                          self.driver.allocate_fully_specified_segment,
                          self.context, **expected)


class VlanSyncServiceTest(testlib_api.SqlTestCase):
    """Test that VLANs are synchronized between EOS and Neutron."""

    def setUp(self):
        super(VlanSyncServiceTest, self).setUp()
        self.rpc = mock.MagicMock()
        self.sync_service = VlanSyncService(self.rpc)

    def _ensure_in_db(self, assigned, allocated, available):
        session = db_api.get_reader_session()
        with session.begin():
            vlans = session.query(vlanallocation.VlanAllocation).all()
            self.assertEqual(len(vlans), len(assigned))
            used_vlans = []
            available_vlans = []
            for vlan in vlans:
                self.assertIn(vlan.vlan_id, assigned)

                if vlan.vlan_id in available:
                    self.assertFalse(vlan.allocated)
                    available_vlans.append(vlan.vlan_id)
                elif vlan.vlan_id in allocated:
                    self.assertTrue(vlan.allocated)
                    used_vlans.append(vlan.vlan_id)
            self.assertEqual(set(used_vlans), set(allocated))
            self.assertEqual(set(available_vlans), set(available))
        session.commit()

    def _get_vlan_allocations(self):
        session = db_api.get_reader_session()
        vlan_allocations = {
            'available_vlans': [],
            'allocated_vlans': [],
        }
        with session.begin():
            vlans = session.query(vlanallocation.VlanAllocation).all()
            for vlan in vlans:
                if vlan.allocated:
                    vlan_allocations['allocated_vlans'].append(vlan.vlan_id)
                else:
                    vlan_allocations['available_vlans'].append(vlan.vlan_id)
        session.commit()
        return vlan_allocations

    def test_synchronization_test(self):
        """Test VLAN sync based on allocated VLANs in db and CVX"""

        # Add entries to vlan allocation table with the following range
        VLAN_MIN = 100
        VLAN_MAX = 300
        PHYSNET = 'default'
        driver = type_vlan.VlanTypeDriver()
        driver.network_vlan_ranges = {
                PHYSNET: [(VLAN_MIN, VLAN_MAX)]}
        driver._sync_vlan_allocations()
        ctx = context.get_admin_context()

        # Before starting sync, allocate vlans by creating networks
        net_id1 = '2632253f-0df6-4270-bfab-3f4f5f27b46d'
        net_id2 = 'a9b81939-d48f-4bbb-b111-22270aefa055'
        seg1 = '6b246b4e-7998-4277-a942-c2cb9a32cd4e'
        seg2 = '6c9c9ed4-0c70-482e-8e7f-41be4b85c042'
        utils.create_networks([{'id': net_id1,
                                'project_id': 'p1'},
                               {'id': net_id2,
                                'project_id': ''}])
        utils.create_segments([{'id': seg1,
                                'network_id': net_id1,
                                'network_type': 'vlan',
                                'segmentation_id': VLAN_MIN,
                                'physical_network': PHYSNET},
                               {'id': seg2,
                                'network_id': net_id2,
                                'network_type': 'vlan',
                                'segmentation_id': VLAN_MAX,
                                'physical_network': PHYSNET}])
        segments = [{api.NETWORK_TYPE: n_const.TYPE_VLAN,
                     api.PHYSICAL_NETWORK: PHYSNET,
                     api.SEGMENTATION_ID: VLAN_MIN},
                    {api.NETWORK_TYPE: n_const.TYPE_VLAN,
                     api.PHYSICAL_NETWORK: PHYSNET,
                     api.SEGMENTATION_ID: VLAN_MAX}]
        # Reserve the vlans that are used in the created network
        for segment in segments:
            driver.reserve_provider_segment(ctx, segment)

        # Test case that vlan resource pool is empty
        self.rpc.get_vlan_allocation.return_value = {
            'assignedVlans': '10',
            'availableVlans': '',
            'allocatedVlans': ''
        }
        self.sync_service.synchronize()
        self.assertTrue(self.sync_service._force_sync)

        # Verify no changes in vlan allocations
        vlans = self._get_vlan_allocations()
        assigned_vlans = list(set(range(VLAN_MIN, VLAN_MAX + 1)))
        allocated_vlans = [VLAN_MIN, VLAN_MAX]
        available_vlans = list(set(assigned_vlans) - set(allocated_vlans))
        self.assertEqual(set(vlans['available_vlans']), set(available_vlans))
        self.assertEqual(set(vlans['allocated_vlans']), set(allocated_vlans))

        # Test case that vlan resource pool does not have allocated vlans
        self.rpc.get_vlan_allocation.return_value = {
            'assignedVlans': '10-20, 50-60, %s, %s' % (VLAN_MIN, VLAN_MAX),
            'availableVlans': '10-20, 50-60',
            'allocatedVlans': ''
        }
        self.sync_service.synchronize()
        available_vlans = list(set(range(10, 21)) | set(range(50, 61)))
        assigned_vlans = list(set(available_vlans) | set(allocated_vlans))
        self._ensure_in_db(assigned_vlans, allocated_vlans, available_vlans)

        # Test case that vlan resource pool is has updated resources
        self.rpc.get_vlan_allocation.return_value = {
            'assignedVlans': '200-220, %s, %s' % (VLAN_MIN, VLAN_MAX),
            'availableVlans': '200-220',
            'allocatedVlans': '%s, %s' % (VLAN_MIN, VLAN_MAX)
        }
        available_vlans = list(set(range(200, 221)))
        assigned_vlans = list(set(available_vlans) | set(allocated_vlans))
        self.sync_service.synchronize()
        self._ensure_in_db(assigned_vlans, allocated_vlans, available_vlans)

    def test_synchronization_test_with_data_from_cvx(self):
        """Test VLAN sync based on data from CVX"""

        self.rpc.get_vlan_allocation.return_value = {
            'assignedVlans': '51-60,71-80',
            'availableVlans': '51-55,71,73,75,77,79',
            'allocatedVlans': '56-60,72,74,76,78,80'
        }
        assigned_vlans = list(set(range(51, 61)) | set(range(71, 81)))
        available_vlans = [51, 52, 53, 54, 55, 71, 73, 75, 77, 79]
        allocated_vlans = list(set(assigned_vlans) - set(available_vlans))
        self.sync_service.synchronize()

        self._ensure_in_db(assigned_vlans, allocated_vlans, available_vlans)
